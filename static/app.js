/* Signage CMS dashboard (vanilla JS, DOM built with h() so user text is never parsed as HTML). */
(() => {
  'use strict';
  const S = { me: null, view: 'screens', clientFilter: '', clients: [], timer: null };

  // ------------------------------------------------------------------ helpers
  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
      else if (k === 'class') el.className = v;
      else if (k === 'value' || k === 'checked' || k === 'disabled' || k === 'selected' || k === 'muted') el[k] = v;
      else el.setAttribute(k, v === true ? '' : v);
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }
  const $app = () => document.getElementById('app');
  async function api(method, path, data) {
    const opt = { method, headers: { 'X-CMS': '1' }, credentials: 'same-origin' };
    if (data instanceof FormData) opt.body = data;
    else if (data !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(data); }
    const r = await fetch(path, opt);
    let j = null;
    try { j = await r.json(); } catch (e) { /* no body */ }
    if (r.status === 401 && S.me) { S.me = null; renderLogin(); throw new Error('Signed out'); }
    if (!r.ok) throw new Error((j && j.error) || `Request failed (${r.status})`);
    return j;
  }
  let toastT;
  function toast(msg, bad) {
    const t = document.getElementById('toast');
    t.textContent = msg; t.className = 'show' + (bad ? ' bad' : '');
    clearTimeout(toastT); toastT = setTimeout(() => { t.className = ''; }, bad ? 5000 : 2500);
  }
  const guard = (fn) => async (...a) => { try { return await fn(...a); } catch (e) { toast(e.message, true); } };
  const isAdmin = () => S.me && S.me.role === 'admin';
  function fmtBytes(n) { return n > 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n > 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1e3)) + ' KB'; }
  function ago(ts) {
    if (!ts) return 'never';
    const s = Math.max(0, Math.round(Date.now() / 1000 - ts));
    return s < 60 ? `${s}s ago` : s < 3600 ? `${Math.floor(s / 60)} min ago` : s < 86400 ? `${Math.floor(s / 3600)} h ago` : `${Math.floor(s / 86400)} d ago`;
  }
  function modal(title, body, buttons, cls) {
    const ov = h('div', { class: 'overlay' });
    const close = () => ov.remove();
    const foot = h('footer', {}, (buttons || []).map((b) =>
      h('button', { class: 'btn ' + (b.cls || ''), onclick: guard(async () => { if ((await b.run(close)) !== false && b.close !== false) close(); }) }, b.label)));
    ov.append(h('div', { class: 'modal ' + (cls || '') },
      h('header', {}, h('h3', {}, title), h('button', { class: 'xbtn', onclick: close, 'aria-label': 'Close' }, '×')),
      h('div', { class: 'mbody' }, body), buttons && buttons.length ? foot : null));
    ov.addEventListener('mousedown', (e) => { if (e.target === ov) close(); });
    document.body.append(ov);
    return { close, el: ov };
  }
  function confirmBox(text, label, run) {
    modal('Please confirm', h('p', {}, text), [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label, cls: 'danger', run }], 'sm');
  }
  function field(label, input) { return h('label', { class: 'f' }, h('span', {}, label), input); }
  function clientName(id) { const c = S.clients.find((x) => x.id === id); return c ? c.name : ''; }

  // ------------------------------------------------------------------ login + shell
  function renderLogin() {
    clearInterval(S.timer);
    const email = h('input', { type: 'email', autocomplete: 'username', required: true });
    const pw = h('input', { type: 'password', autocomplete: 'current-password', required: true });
    const msg = h('div', { class: 'err' });
    const form = h('form', { class: 'card login', onsubmit: async (e) => {
      e.preventDefault(); msg.textContent = '';
      try { S.me = await api('POST', '/api/login', { email: email.value, password: pw.value }); await boot(); }
      catch (er) { msg.textContent = er.message; }
    } }, h('h1', {}, 'Signage CMS'), field('Email', email), field('Password', pw), msg,
      h('button', { class: 'btn', style: 'width:100%' }, 'Sign in'));
    $app().replaceChildren(form);
  }

  async function boot() {
    try { S.me = S.me || await api('GET', '/api/me'); } catch (e) { return renderLogin(); }
    S.clients = await api('GET', '/api/clients');
    if (!isAdmin()) S.clientFilter = String(S.me.client_id);
    go(S.view);
  }

  const NAV = [['screens', 'Screens'], ['media', 'Media'], ['playlists', 'Playlists'], ['clients', 'Clients & sites', true], ['users', 'Users', true]];
  function shell(content) {
    const nav = h('div', { class: 'nav' }, NAV.filter((n) => !n[2] || isAdmin()).map((n) =>
      h('button', { class: S.view === n[0] ? 'on' : '', onclick: () => go(n[0]) }, n[1])));
    const filter = isAdmin() && (S.view === 'media' || S.view === 'playlists')
      ? h('select', { onchange: (e) => { S.clientFilter = e.target.value; go(S.view); }, title: 'Client' },
        h('option', { value: '' }, 'All clients'),
        S.clients.map((c) => h('option', { value: c.id, selected: String(c.id) === S.clientFilter }, c.name))) : null;
    $app().replaceChildren(
      h('div', { class: 'topbar' }, h('div', { class: 'brand' }, h('img', { src: '/static/icon.svg', alt: '' }), 'Signage CMS'), nav, filter,
        h('div', { class: 'userbox' }, h('span', {}, S.me.client_name ? `${S.me.name || S.me.email} · ${S.me.client_name}` : (S.me.name || S.me.email)),
          h('button', { class: 'btn sec sm', onclick: accountModal }, 'Account'),
          h('button', { class: 'btn sec sm', onclick: guard(async () => { await api('POST', '/api/logout'); S.me = null; renderLogin(); }) }, 'Sign out'))),
      h('main', {}, content));
  }
  function go(view) {
    clearInterval(S.timer);
    S.view = view;
    ({ screens: viewScreens, media: viewMedia, playlists: viewPlaylists, clients: viewClients, users: viewUsers }[view])().catch((e) => toast(e.message, true));
  }

  function accountModal() {
    const cur = h('input', { type: 'password', autocomplete: 'current-password' }), nw = h('input', { type: 'password', autocomplete: 'new-password' });
    modal('Change password', [field('Current password', cur), field('New password (min 8 characters)', nw)],
      [{ label: 'Cancel', cls: 'sec', run: () => {} },
        { label: 'Change', run: async () => { await api('POST', '/api/me/password', { current: cur.value, new: nw.value }); toast('Password changed'); } }], 'sm');
  }

  // ------------------------------------------------------------------ screens
  async function viewScreens() {
    const [screens, sites] = await Promise.all([api('GET', '/api/screens'), api('GET', '/api/sites')]);
    const wrapEl = h('div');
    const draw = (list) => {
      const groups = new Map();
      sites.forEach((s) => groups.set(s.id, { site: s, screens: [] }));
      list.forEach((sc) => { if (groups.has(sc.site_id)) groups.get(sc.site_id).screens.push(sc); });
      const out = [...groups.values()].map((g) => h('div', { class: 'group' },
        h('h2', {}, `${isAdmin() ? g.site.client_name + ' — ' : ''}${g.site.name}`),
        g.screens.length ? h('div', { class: 'grid' }, g.screens.map(screenCard)) : h('div', { class: 'mute' }, 'No screens at this site yet.')));
      wrapEl.replaceChildren(...(out.length ? out : [h('div', { class: 'empty card' }, isAdmin() ? 'No sites yet. Create a client under "Clients & sites", then add a site and a screen.' : 'No screens have been set up for you yet. Please contact your provider.')]));
    };
    draw(screens);
    shell([h('div', { class: 'bar' }, h('h1', { class: 'grow' }, 'Screens'),
      isAdmin() ? [h('button', { class: 'btn sec', onclick: () => addSiteModal() }, '+ Site'), h('button', { class: 'btn', onclick: () => addScreenModal(sites) }, '+ Screen')] : null), wrapEl]);
    S.timer = setInterval(async () => {
      if (document.querySelector('.overlay')) return;
      try { draw(await api('GET', '/api/screens')); } catch (e) { /* ignore */ }
    }, 15000);
  }

  function screenCard(sc) {
    const np = sc.now_playing || {};
    const playing = [np.main, np.side].filter(Boolean).join(' | ');
    return h('div', { class: 'card screen' },
      h('div', { class: 'shot' }, sc.shot_at ? h('img', { src: `/api/screens/${sc.id}/screenshot?t=${sc.shot_at}`, alt: 'Preview', onerror: (e) => e.target.remove() }) : 'No preview yet'),
      h('div', { class: 'row' }, h('b', { class: 'grow' }, sc.name), h('span', { class: 'badge ' + (sc.online ? 'on' : 'off') }, sc.online ? 'Online' : 'Offline')),
      h('div', { class: 'mute' }, `Last seen ${ago(sc.last_seen)}`),
      h('div', { class: 'mute' }, playing ? `Now playing: ${playing}` : 'Nothing playing'),
      h('button', { class: 'btn sm', onclick: () => screenModal(sc.id) }, 'Manage'));
  }

  function addSiteModal() {
    const cl = h('select', {}, S.clients.map((c) => h('option', { value: c.id }, c.name)));
    const name = h('input', { type: 'text', placeholder: 'e.g. Chunkankadai showroom' });
    const addr = h('input', { type: 'text' });
    if (!S.clients.length) return toast('Create a client first', true);
    modal('Add site', [field('Client', cl), field('Site name', name), field('Address (optional)', addr)],
      [{ label: 'Cancel', cls: 'sec', run: () => {} },
        { label: 'Add site', run: async () => { await api('POST', '/api/sites', { client_id: +cl.value, name: name.value, address: addr.value }); go('screens'); } }], 'sm');
  }
  function addScreenModal(sites) {
    if (!sites.length) return toast('Add a site first', true);
    const site = h('select', {}, sites.map((s) => h('option', { value: s.id }, `${s.client_name} — ${s.name}`)));
    const name = h('input', { type: 'text', placeholder: 'e.g. Lobby standee' });
    modal('Add screen', [field('Site', site), field('Screen name', name)],
      [{ label: 'Cancel', cls: 'sec', run: () => {} },
        { label: 'Create', run: async (close) => { const sc = await api('POST', '/api/screens', { site_id: +site.value, name: name.value }); close(); await go('screens'); screenModal(sc.id); return false; } }], 'sm');
  }

  const DAYS = [[1, 'Mon'], [2, 'Tue'], [3, 'Wed'], [4, 'Thu'], [5, 'Fri'], [6, 'Sat'], [0, 'Sun']];
  async function screenModal(id) {
    const sc = await api('GET', `/api/screens/${id}`);
    const pls = await api('GET', `/api/playlists?client_id=${sc.client_id}`);
    const plSel = (val, none) => h('select', {}, h('option', { value: '' }, none), pls.map((p) => h('option', { value: p.id, selected: p.id === val }, p.name)));
    const name = h('input', { type: 'text', value: sc.name });
    const tz = h('input', { type: 'text', value: sc.tz, list: 'tzlist' });
    const tzlist = h('datalist', { id: 'tzlist' }, ['Asia/Kolkata', 'Asia/Dubai', 'Asia/Singapore', 'Europe/London', 'America/New_York', 'UTC'].map((z) => h('option', { value: z })));
    const rot = h('select', {}, [0, 90, 180, 270].map((r) => h('option', { value: r, selected: r === sc.rotation }, r + '°' + (r === 0 ? ' (none)' : ''))));
    const fit = h('select', {}, [['contain', 'Fit inside (no cropping)'], ['cover', 'Fill screen (may crop)']].map((o) => h('option', { value: o[0], selected: o[0] === sc.fit }, o[1])));
    const muted = h('input', { type: 'checkbox', checked: sc.muted });
    const def = plSel(sc.default_playlist_id, '— none —');
    const layout = h('select', { onchange: () => sync() }, [['full', 'Full screen'], ['split', 'Split (two zones, top/bottom)']].map((o) => h('option', { value: o[0], selected: o[0] === sc.layout }, o[1])));
    const ratio = h('input', { type: 'number', min: 20, max: 90, value: sc.split_ratio, style: 'width:80px' });
    const side = plSel(sc.split_playlist_id, '— none —');
    const splitBox = h('div', { class: 'cols' }, field('Top zone height (%)', ratio), field('Bottom zone playlist', side));
    const tOn = h('input', { type: 'checkbox', checked: sc.ticker_enabled });
    const tText = h('input', { type: 'text', value: sc.ticker_text, maxlength: 500, placeholder: 'Scrolling message shown along the bottom' });
    const tSpeed = h('input', { type: 'range', min: 1, max: 10, value: sc.ticker_speed });
    const tBg = h('input', { type: 'color', value: sc.ticker_bg }), tFg = h('input', { type: 'color', value: sc.ticker_fg });
    const sync = () => { splitBox.style.display = layout.value === 'split' ? '' : 'none'; };
    sync();

    // schedule rules
    let rules = sc.rules.map((r) => ({ ...r }));
    const rulesBox = h('div');
    const drawRules = () => {
      rulesBox.replaceChildren(...(rules.length ? rules.map((r, i) => {
        const sel = plSel(r.playlist_id, 'Choose playlist');
        sel.onchange = () => { r.playlist_id = sel.value ? +sel.value : null; };
        const chips = h('div', { class: 'chips' }, DAYS.map(([d, n]) => h('span', { class: 'chip' + (r.days.includes(d) ? ' on' : ''), onclick: (e) => {
          r.days = r.days.includes(d) ? r.days.filter((x) => x !== d) : [...r.days, d]; e.target.classList.toggle('on'); } }, n)));
        const st = h('input', { type: 'time', value: r.start, onchange: (e) => { r.start = e.target.value; } });
        const en = h('input', { type: 'time', value: r.end, onchange: (e) => { r.end = e.target.value; } });
        return h('div', { class: 'rule' }, sel, chips, st, en, h('button', { class: 'btn sec sm', onclick: () => { rules.splice(i, 1); drawRules(); } }, 'Remove'));
      }) : [h('div', { class: 'mute' }, 'No schedule rules. The default playlist plays all day.')]));
    };
    drawRules();
    const url = `${location.origin}/p/${sc.token}`;
    const info = sc.player_info || {};

    const body = [tzlist,
      h('div', { class: 'cols' }, field('Screen name', name), field('Time zone (for schedules)', tz)),
      h('h2', {}, 'Display'),
      h('div', { class: 'cols' }, field('Rotate content', rot), field('Picture fit', fit)),
      h('label', { class: 'f' }, muted, ' Mute video sound (recommended: browsers often block sound on autoplay)'),
      h('h2', {}, 'Content'),
      h('div', { class: 'cols' }, field('Default playlist', def), field('Layout', layout)),
      splitBox,
      h('h2', {}, 'Scrolling ticker'),
      h('label', { class: 'f' }, tOn, ' Show ticker at bottom'), field('Message', tText),
      h('div', { class: 'row' }, h('label', {}, 'Speed ', tSpeed), h('label', {}, 'Background ', tBg), h('label', {}, 'Text ', tFg)),
      h('h2', {}, 'Schedule (optional)'),
      h('div', { class: 'mute' }, 'Rules are checked from top to bottom; the first match plays. Outside all rules the default playlist plays. Overnight ranges (e.g. 22:00–06:00) are supported.'),
      rulesBox,
      h('div', { style: 'margin-top:8px' }, h('button', { class: 'btn sec sm', onclick: () => { rules.push({ playlist_id: pls[0] ? pls[0].id : null, days: [1, 2, 3, 4, 5, 6, 0], start: '09:00', end: '18:00' }); drawRules(); } }, '+ Add rule')),
      h('h2', {}, 'Player'),
      h('div', { class: 'mute' }, 'Open this address full-screen in the browser on the standee:'),
      h('div', { class: 'url' }, url),
      h('div', { class: 'row', style: 'margin-top:8px' },
        h('button', { class: 'btn sec sm', onclick: guard(async () => { await navigator.clipboard.writeText(url); toast('Link copied'); }) }, 'Copy link'),
        h('button', { class: 'btn sec sm', onclick: guard(async () => { await api('POST', `/api/screens/${id}/command`, { command: 'reload' }); toast('Reload sent (applies within ~30 s)'); }) }, 'Reload player'),
        h('button', { class: 'btn sec sm', onclick: guard(async () => { await api('POST', `/api/screens/${id}/command`, { command: 'screenshot' }); toast('Preview requested (arrives within ~30 s)'); }) }, 'Request preview'),
        h('button', { class: 'btn sec sm', title: 'Rebuilds the web view inside the Android app (reloads the page in a browser)', onclick: guard(async () => { await api('POST', `/api/screens/${id}/command`, { command: 'restart_app' }); toast('Restart sent (applies within ~30 s)'); }) }, 'Restart app'),
        isAdmin() ? h('button', { class: 'btn sec sm', onclick: () => confirmBox('Create a new link? The current link on the standee will stop working until you enter the new one.', 'New link', async (c) => { await api('POST', `/api/screens/${id}/regenerate-token`); c(); screenModal(id); }) }, 'New link') : null),
      h('div', { class: 'mute', style: 'margin-top:8px' }, `Last seen ${ago(sc.last_seen)}${sc.last_ip ? ' from ' + sc.last_ip : ''}. `,
        info.viewport ? `Viewport ${info.viewport}. ` : '', info.cached != null ? `${info.cached} file(s) cached offline. ` : '', info.ua ? h('div', {}, info.ua) : null),
      info.app ? h('div', { class: 'mute', style: 'margin-top:6px' },
        `Android app ${info.app.appVersion || '?'} \u00b7 ${info.app.model || ''} (Android ${info.app.android || '?'}) \u00b7 network ${info.app.net || '?'} \u00b7 up ${info.app.uptimeMin ?? '?'} min \u00b7 RAM free ${info.app.ramAvailMb ?? '?'}/${info.app.ramTotalMb ?? '?'} MB \u00b7 storage free ${info.app.storageFreeMb ?? '?'} MB \u00b7 render ${info.app.scale || 1}\u00d7`,
        (info.app.storageFreeMb != null && info.app.storageFreeMb < 2000) ? h('div', { class: 'warn' }, '\u26a0 Low storage on the board: keep this screen\'s media small.') : null,
        (info.app.ramAvailMb != null && info.app.ramAvailMb < 300) ? h('div', { class: 'warn' }, '\u26a0 Low free memory on the board.') : null) : null,
      isAdmin() ? h('div', { style: 'margin-top:14px' }, h('button', { class: 'btn danger sm', onclick: () => confirmBox(`Delete screen "${sc.name}"? This cannot be undone.`, 'Delete', async (c) => { await api('DELETE', `/api/screens/${id}`); c(); document.querySelectorAll('.overlay').forEach((o) => o.remove()); go('screens'); }) }, 'Delete screen')) : null];

    modal(`${sc.client_name} — ${sc.site_name} — ${sc.name}`, body, [
      { label: 'Close', cls: 'sec', run: () => {} },
      { label: 'Save changes', close: false, run: async () => {
        if (rules.some((r) => !r.playlist_id || !r.days.length || !r.start || !r.end)) throw new Error('Each rule needs a playlist, at least one day, and start/end times');
        await api('PATCH', `/api/screens/${id}`, {
          name: name.value, tz: tz.value, rotation: +rot.value, fit: fit.value, muted: muted.checked,
          default_playlist_id: def.value ? +def.value : null, layout: layout.value, split_ratio: +ratio.value || 70,
          split_playlist_id: side.value ? +side.value : null, ticker_enabled: tOn.checked, ticker_text: tText.value,
          ticker_speed: +tSpeed.value, ticker_bg: tBg.value, ticker_fg: tFg.value, rules });
        toast('Saved. The screen updates within ~30 seconds.'); } }]);
  }

  // ------------------------------------------------------------------ media
  const filterQuery = () => (S.clientFilter ? `?client_id=${S.clientFilter}` : '');
  function mediaThumb(m) {
    if (m.kind === 'image') return h('img', { class: 'thumb', src: m.src, alt: '', loading: 'lazy' });
    if (m.kind === 'video') return h('video', { class: 'thumb', src: m.src + '#t=0.5', preload: 'metadata', muted: true });
    return h('div', { class: 'thumb ph' }, 'web page');
  }
  async function viewMedia() {
    const items = await api('GET', '/api/media' + filterQuery());
    const fileIn = h('input', { type: 'file', multiple: true, accept: '.jpg,.jpeg,.png,.gif,.webp,.mp4,.m4v,.webm', style: 'display:none', onchange: () => upload([...fileIn.files]) });
    const status = h('div', { class: 'mute' });
    const needClient = () => { if (!S.clientFilter) { toast('Choose a client in the top bar first', true); return true; } return false; };
    const upload = async (files) => {
      if (needClient()) return;
      for (const f of files) {
        const bar = h('i'); const row = h('div', {}, `Uploading ${f.name}`, h('div', { class: 'progress' }, bar)); status.append(row);
        try {
          await new Promise((res, rej) => {
            const x = new XMLHttpRequest(); x.open('POST', '/api/media'); x.setRequestHeader('X-CMS', '1');
            x.upload.onprogress = (e) => { if (e.lengthComputable) bar.style.width = (100 * e.loaded / e.total) + '%'; };
            x.onload = () => { let j = {}; try { j = JSON.parse(x.responseText); } catch (e) {} x.status < 300 ? res() : rej(new Error(j.error || `Upload failed (${x.status})`)); };
            x.onerror = () => rej(new Error('Network error during upload'));
            const fd = new FormData(); fd.append('file', f); fd.append('client_id', S.clientFilter); x.send(fd);
          });
        } catch (e) { toast(`${f.name}: ${e.message}`, true); }
        row.remove();
      }
      go('media');
    };
    const grid = items.length ? h('div', { class: 'grid' }, items.map((m) => h('div', { class: 'card mcard' }, mediaThumb(m),
      h('b', {}, m.name),
      h('div', { class: 'mute' }, [isAdmin() ? m.client_name + ' · ' : '', m.kind, m.size ? ' · ' + fmtBytes(m.size) : '', m.width ? ` · ${m.width}×${m.height}` : '', m.kind !== 'video' ? ` · ${m.duration}s default` : ''].join('')),
      m.warn ? h('div', { class: 'warn' }, '⚠ ' + m.warn) : null,
      h('div', { class: 'row' }, h('button', { class: 'btn sec sm', onclick: () => editMedia(m) }, 'Edit'),
        h('button', { class: 'btn sec sm', onclick: () => confirmBox(`Delete "${m.name}"? It will also be removed from any playlists.`, 'Delete', async () => { await api('DELETE', `/api/media/${m.id}`); go('media'); }) }, 'Delete')))))
      : h('div', { class: 'empty card' }, 'No media yet. Upload images (jpg, png, webp, gif) or videos (mp4 H.264, webm).');
    shell([h('div', { class: 'bar' }, h('h1', { class: 'grow' }, 'Media'),
      h('button', { class: 'btn', onclick: () => { if (!needClient()) fileIn.click(); } }, 'Upload files'),
      h('button', { class: 'btn sec', onclick: () => { if (!needClient()) webModal(); } }, '+ Web page'), fileIn),
    h('div', { class: 'mute', style: 'margin-bottom:10px' }, 'Best results on a 9:16 portrait standee: 1080×1920 images and H.264 MP4 videos at 1080×1920.'), status, grid]);
  }
  function webModal() {
    const url = h('input', { type: 'text', placeholder: 'https://example.com/menu' }), name = h('input', { type: 'text' });
    modal('Add web page', [h('p', { class: 'mute' }, 'Some sites refuse to be shown inside another page and will appear blank. Test it on the screen.'), field('Address', url), field('Name (optional)', name)],
      [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Add', run: async () => { await api('POST', '/api/media', { client_id: +S.clientFilter, url: url.value, name: name.value }); go('media'); } }], 'sm');
  }
  function editMedia(m) {
    const name = h('input', { type: 'text', value: m.name }), dur = h('input', { type: 'number', min: 1, max: 3600, value: m.duration });
    modal('Edit media', [field('Name', name), m.kind !== 'video' ? field('Default display time (seconds)', dur) : h('div', { class: 'mute' }, 'Videos play to the end.')],
      [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Save', run: async () => { await api('PATCH', `/api/media/${m.id}`, { name: name.value, duration: +dur.value || m.duration }); go('media'); } }], 'sm');
  }

  // ------------------------------------------------------------------ playlists
  async function viewPlaylists(selectedId) {
    const lists = await api('GET', '/api/playlists' + filterQuery());
    const pane = h('div');
    const listEl = h('div', { class: 'plist' });
    const open = (p) => { [...listEl.children].forEach((b) => b.classList.toggle('on', +b.dataset.id === p.id)); editor(p, pane); };
    lists.forEach((p) => listEl.append(h('button', { 'data-id': p.id, onclick: () => open(p) }, h('b', {}, p.name), h('div', { class: 'mute' }, `${isAdmin() ? p.client_name + ' · ' : ''}${p.items.length} item(s)`))));
    if (!lists.length) listEl.append(h('div', { class: 'mute' }, 'No playlists yet.'));
    shell([h('div', { class: 'bar' }, h('h1', { class: 'grow' }, 'Playlists'), h('button', { class: 'btn', onclick: newPlaylist }, '+ New playlist')),
      h('div', { class: 'split' }, listEl, pane)]);
    const pick = lists.find((p) => p.id === selectedId) || lists[0];
    if (pick) open(pick); else pane.append(h('div', { class: 'empty card' }, 'Create a playlist, then add media to it.'));
  }
  function newPlaylist() {
    const name = h('input', { type: 'text', placeholder: 'e.g. Morning offers' });
    const cl = isAdmin() && !S.clientFilter ? h('select', {}, S.clients.map((c) => h('option', { value: c.id }, c.name))) : null;
    if (cl && !S.clients.length) return toast('Create a client first', true);
    modal('New playlist', [cl ? field('Client', cl) : null, field('Name', name)],
      [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Create', run: async () => {
        const p = await api('POST', '/api/playlists', { name: name.value, client_id: cl ? +cl.value : +S.clientFilter }); viewPlaylists(p.id); } }], 'sm');
  }
  async function editor(p, pane) {
    const media = await api('GET', `/api/media?client_id=${p.client_id}`);
    const byId = new Map(media.map((m) => [m.id, m]));
    let items = p.items.filter((i) => byId.has(i.media_id)).map((i) => ({ ...i }));
    const name = h('input', { type: 'text', value: p.name, style: 'width:100%' });
    const tbody = h('tbody'), total = h('span', { class: 'mute' });
    const draw = () => {
      let secs = 0, hasVideo = false;
      tbody.replaceChildren(...(items.length ? items.map((it, i) => {
        const m = byId.get(it.media_id);
        if (m.kind === 'video') hasVideo = true; else secs += it.duration;
        const dur = m.kind === 'video' ? h('span', { class: 'mute' }, 'plays fully') : h('input', { type: 'number', min: 1, max: 3600, value: it.duration, style: 'width:70px', onchange: (e) => { it.duration = Math.max(1, +e.target.value || 10); draw(); } });
        return h('tr', {}, h('td', {}, i + 1), h('td', {}, mediaThumb(m)), h('td', {}, h('b', {}, m.name), h('div', { class: 'mute' }, m.kind)), h('td', {}, dur),
          h('td', {}, h('div', { class: 'row' },
            h('button', { class: 'btn sec sm', disabled: i === 0, onclick: () => { [items[i - 1], items[i]] = [items[i], items[i - 1]]; draw(); } }, '↑'),
            h('button', { class: 'btn sec sm', disabled: i === items.length - 1, onclick: () => { [items[i + 1], items[i]] = [items[i], items[i + 1]]; draw(); } }, '↓'),
            h('button', { class: 'btn sec sm', onclick: () => { items.splice(i, 1); draw(); } }, 'Remove'))));
      }) : [h('tr', {}, h('td', { colspan: 5, class: 'empty' }, 'This playlist is empty. Click "Add media".'))]));
      total.textContent = items.length ? `${items.length} item(s) · images/pages ${secs}s${hasVideo ? ' + video length' : ''}` : '';
    };
    draw();
    const add = () => {
      const chosen = new Set();
      const grid = h('div', { class: 'grid' }, media.length ? media.map((m) => {
        const c = h('div', { class: 'card mcard', style: 'cursor:pointer', onclick: () => { chosen.has(m.id) ? chosen.delete(m.id) : chosen.add(m.id); c.classList.toggle('sel'); } }, mediaThumb(m), h('b', {}, m.name));
        return c;
      }) : [h('div', { class: 'empty' }, 'No media for this client yet. Upload some on the Media page first.')]);
      modal('Add media', grid, [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Add selected', run: () => {
        [...chosen].map((id) => byId.get(id)).forEach((m) => items.push({ media_id: m.id, duration: m.duration })); draw(); } }]);
    };
    pane.replaceChildren(h('div', { class: 'card' },
      h('div', { class: 'row', style: 'margin-bottom:10px' }, name,
        h('button', { class: 'btn sec', onclick: add }, '+ Add media'),
        h('button', { class: 'btn', onclick: guard(async () => { await api('PUT', `/api/playlists/${p.id}`, { name: name.value, items }); toast('Playlist saved. Screens update within ~30 seconds.'); viewPlaylists(p.id); }) }, 'Save'),
        h('button', { class: 'btn danger', onclick: () => confirmBox(`Delete playlist "${p.name}"? Screens using it will stop showing it.`, 'Delete', async () => { await api('DELETE', `/api/playlists/${p.id}`); viewPlaylists(); }) }, 'Delete')),
      h('table', {}, h('thead', {}, h('tr', {}, ['#', 'Preview', 'Media', 'Time', ''].map((x) => h('th', {}, x)))), tbody), h('div', { style: 'margin-top:8px' }, total)));
  }

  // ------------------------------------------------------------------ clients & users (admin)
  async function viewClients() {
    const [clients, sites] = await Promise.all([api('GET', '/api/clients'), api('GET', '/api/sites')]);
    S.clients = clients;
    const rows = clients.map((c) => h('div', { class: 'card', style: 'margin-bottom:12px' },
      h('div', { class: 'row' }, h('b', { class: 'grow' }, c.name),
        h('button', { class: 'btn sec sm', onclick: () => renameClient(c) }, 'Rename'),
        h('button', { class: 'btn sec sm', onclick: () => addSiteModal() }, '+ Site'),
        h('button', { class: 'btn danger sm', onclick: () => confirmBox(`Delete client "${c.name}" with ALL its sites, screens, media and playlists? This cannot be undone.`, 'Delete everything', async () => { await api('DELETE', `/api/clients/${c.id}`); go('clients'); }) }, 'Delete')),
      sites.filter((s) => s.client_id === c.id).map((s) => h('div', { class: 'row', style: 'margin-top:8px' }, h('span', { class: 'grow' }, `• ${s.name}`, s.address ? h('span', { class: 'mute' }, ` — ${s.address}`) : null),
        h('button', { class: 'btn sec sm', onclick: () => confirmBox(`Delete site "${s.name}" and its screens?`, 'Delete', async () => { await api('DELETE', `/api/sites/${s.id}`); go('clients'); }) }, 'Delete site')))));
    shell([h('div', { class: 'bar' }, h('h1', { class: 'grow' }, 'Clients & sites'), h('button', { class: 'btn', onclick: () => {
      const name = h('input', { type: 'text', placeholder: 'Client / company name' });
      modal('Add client', [field('Name', name)], [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Add', run: async () => { await api('POST', '/api/clients', { name: name.value }); go('clients'); } }], 'sm'); } }, '+ Client')),
    rows.length ? rows : h('div', { class: 'empty card' }, 'No clients yet.')]);
  }
  function renameClient(c) {
    const name = h('input', { type: 'text', value: c.name });
    modal('Rename client', [field('Name', name)], [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Save', run: async () => { await api('PATCH', `/api/clients/${c.id}`, { name: name.value }); go('clients'); } }], 'sm');
  }
  async function viewUsers() {
    const users = await api('GET', '/api/users');
    const table = h('table', {}, h('thead', {}, h('tr', {}, ['Name', 'Email', 'Role', 'Client', ''].map((x) => h('th', {}, x)))),
      h('tbody', {}, users.map((u) => h('tr', {}, h('td', {}, u.name), h('td', {}, u.email), h('td', {}, u.role), h('td', {}, u.client_name || '—'),
        h('td', {}, h('div', { class: 'row' },
          h('button', { class: 'btn sec sm', onclick: () => {
            const pw = h('input', { type: 'password', autocomplete: 'new-password' });
            modal(`Reset password: ${u.email}`, [field('New password (min 8 characters)', pw)], [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Reset', run: async () => { await api('PATCH', `/api/users/${u.id}`, { password: pw.value }); toast('Password reset'); } }], 'sm'); } }, 'Reset password'),
          u.id === S.me.id ? null : h('button', { class: 'btn sec sm', onclick: () => confirmBox(`Delete user ${u.email}?`, 'Delete', async () => { await api('DELETE', `/api/users/${u.id}`); go('users'); }) }, 'Delete')))))));
    shell([h('div', { class: 'bar' }, h('h1', { class: 'grow' }, 'Users'), h('button', { class: 'btn', onclick: () => {
      const email = h('input', { type: 'email' }), nm = h('input', { type: 'text' }), pw = h('input', { type: 'password', autocomplete: 'new-password' });
      const role = h('select', { onchange: () => { cl.parentElement.style.display = role.value === 'client' ? '' : 'none'; } }, h('option', { value: 'client' }, 'Client (sees only their own screens)'), h('option', { value: 'admin' }, 'Admin (sees everything)'));
      const cl = h('select', {}, S.clients.map((c) => h('option', { value: c.id }, c.name)));
      modal('Add user', [field('Name', nm), field('Email', email), field('Password (min 8 characters)', pw), field('Role', role), field('Client', cl)],
        [{ label: 'Cancel', cls: 'sec', run: () => {} }, { label: 'Create', run: async () => { await api('POST', '/api/users', { name: nm.value, email: email.value, password: pw.value, role: role.value, client_id: role.value === 'client' ? +cl.value : null }); go('users'); } }], 'sm'); } }, '+ User')), table]);
  }

  boot();
})();
