// Kuraboshi web page. Plain JavaScript, no build step.
// Every piece of text from the server is added as text, never as HTML, so a
// file or user name can't inject anything into the page.
'use strict';

const root = document.getElementById('root');
const S = { state: null, page: null, drive: null, path: '', notice: null, tab: 'all', sel: 'new', code: null };

function $(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k in el) el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat(3)) if (kid != null && kid !== false) el.append(kid);
  return el;
}

async function api(method, url, body) {
  const opt = { method, headers: { 'X-Kuraboshi': '1' } };
  if (body instanceof Blob) opt.body = body;
  else if (body !== undefined) { opt.body = JSON.stringify(body); opt.headers['Content-Type'] = 'application/json'; }
  const res = await fetch(url, opt);
  if (res.status === 401 && S.state && S.state.me) { await boot(); throw new Error('Please sign in again.'); }
  if (!res.ok) {
    let text = 'Something went wrong. Try again.';
    try { const d = (await res.json()).detail; if (typeof d === 'string') text = d; } catch (e) { /* keep default */ }
    throw new Error(text);
  }
  return res.json();
}

const size = (n) => {
  const units = ['bytes', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
  return (i === 0 ? n : n >= 100 ? Math.round(n) : n.toFixed(1)) + ' ' + units[i];
};
const when = (secs) => {
  const d = new Date(secs * 1000), now = new Date();
  const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  if (d.toDateString() === now.toDateString()) return 'Today, ' + time;
  return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ', ' + time;
};
const q = (drive, path) => 'drive=' + encodeURIComponent(drive) + '&path=' + encodeURIComponent(path);
const join = (a, b) => (a ? a + '/' + b : b);
const LEVEL_WORDS = { owner: 'Owner', admin: 'Admin', member: 'Member', guest: 'Guest' };

function svg(d) {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('width', '20'); s.setAttribute('height', '20');
  s.setAttribute('fill', 'none'); s.setAttribute('stroke', 'currentColor'); s.setAttribute('stroke-width', '2');
  s.setAttribute('stroke-linecap', 'round'); s.setAttribute('stroke-linejoin', 'round'); s.setAttribute('aria-hidden', 'true');
  const p = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  p.setAttribute('d', d); s.append(p);
  return s;
}
const ICON = {
  bin: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6',
  down: 'M12 4v12M7 11l5 5 5-5M5 20h14',
  folder: 'M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z',
};

// ---------- uploads ----------
// Files go up in pieces. When the connection drops, it waits and goes on with the
// piece it was at. The bar stays while other pages are opened.
const PIECE = 64 * 1024 * 1024;
const Up = { queue: [], box: null, busy: false, now: null, failed: [], done: 0, stop: false };

function sendFiles(files, drive, path) {
  for (const file of files) Up.queue.push({ file, drive: drive.key, folder: path, path: join(path, file.name) });
  if (!Up.busy) runUploads();
}

function sendPiece(url, blob, onprogress) {
  return new Promise((yes, no) => {
    const x = new XMLHttpRequest();
    Up.now = x;
    let quiet;
    const alive = () => { clearTimeout(quiet); quiet = setTimeout(() => x.abort(), 120000); };
    x.open('PUT', url);
    x.setRequestHeader('X-Kuraboshi', '1');
    x.upload.onprogress = (e) => { alive(); onprogress(e.loaded); };
    x.onloadend = () => {
      clearTimeout(quiet);
      let d = null;
      try { d = JSON.parse(x.responseText); } catch (e) { /* no answer */ }
      if (x.status === 200 && d) return yes(d);
      const ex = new Error(d && typeof d.detail === 'string' ? d.detail : 'The connection was lost.');
      ex.final = x.status >= 400 && x.status < 500 && x.status !== 423 && x.status !== 408 && x.status !== 409 || x.status === 507;
      no(ex);
    };
    alive();
    x.send(blob);
  });
}

async function sendOne(job) {
  const f = job.file, stamp = f.lastModified + '-' + f.size;
  const url = '/api/files/part?' + q(job.drive, job.path) + '&total=' + f.size + '&stamp=' + encodeURIComponent(stamp);
  let at = null, tries = 0;
  const speed = [];
  for (;;) {
    if (Up.stop) throw Object.assign(new Error('Stopped.'), { stopped: true });
    try {
      if (at === null) {
        const res = await fetch(url, { headers: { 'X-Kuraboshi': '1' } });
        const d = await res.json().catch(() => ({}));
        if (!res.ok) throw Object.assign(new Error(typeof d.detail === 'string' ? d.detail : 'The server had a problem.'), { final: res.status < 500 || res.status === 507 });
        at = d.have;
      }
      const from = at;
      const got = await sendPiece(url + '&at=' + from, f.slice(from, from + PIECE), (n) => {
        const now = performance.now();
        speed.push([now, from + n]);
        while (speed.length > 2 && now - speed[0][0] > 8000) speed.shift();
        const span = (now - speed[0][0]) / 1000;
        showUpload(job, from + n, span > 1 ? (from + n - speed[0][1]) / span : 0);
      });
      if (got.done) return;
      if (got.have > from) tries = 0;
      at = got.have;
    } catch (ex) {
      if (Up.stop) continue;
      if (ex.final || ++tries > 60) throw ex;
      at = null;
      speed.length = 0;
      showUpload(job, null, 0, 'The server isn\'t answering. Trying again by itself.');
      await new Promise((r) => setTimeout(r, Math.min(15000, 1000 * tries)));
    }
  }
}

function showUpload(job, sent, perSecond, words) {
  const b = Up.box, f = job.file;
  if (!b) return;
  if (sent !== null) b.bar.style.width = (f.size ? 100 * sent / f.size : 100) + '%';
  b.name.textContent = f.name + (Up.queue.length ? ' (' + Up.queue.length + ' more after this)' : '');
  const left = perSecond > 0 ? (f.size - sent) / perSecond : 0;
  b.text.textContent = words || size(sent) + ' of ' + size(f.size) + (perSecond ? ', ' + size(perSecond) + ' a second' : '')
    + (left > 90 ? ', about ' + Math.round(left / 60) + ' minutes left' : left > 5 ? ', about ' + Math.round(left) + ' seconds left' : '');
}

async function runUploads() {
  Object.assign(Up, { busy: true, stop: false, failed: [], done: 0 });
  const name = $('b', { style: 'overflow-wrap: anywhere' }), text = $('span', { class: 'small muted' }), bar = $('i', { style: 'width: 0' });
  const box = $('div', { class: 'uploads', role: 'status' }, name, $('div', { class: 'bar' }, bar), text,
    $('button', { class: 'btn', onclick: () => { Up.stop = true; Up.queue.length = 0; if (Up.now) Up.now.abort(); } }, 'Stop'));
  Up.box = { box, name, text, bar };
  document.body.append(box);
  const folders = new Set();
  while (Up.queue.length) {
    const job = Up.queue.shift();
    showUpload(job, 0, 0);
    try { await sendOne(job); if (job.done) await job.done(); Up.done++; folders.add(job.drive + '/' + job.folder); }
    catch (ex) { if (ex.stopped) Up.failed.push('Stopped. Upload ' + job.file.name + ' again to go on where it was.'); else Up.failed.push(job.file.name + ': ' + ex.message); }
  }
  box.remove();
  Object.assign(Up, { busy: false, box: null, now: null });
  const text2 = (Up.done ? (Up.done === 1 ? 'One file' : Up.done + ' files') + ' uploaded. ' : '') + Up.failed.join(' ');
  S.notice = { text: text2, bad: Up.failed.length > 0 };
  if (S.page === 'files' && S.drive && folders.has(S.drive.key + '/' + S.path)) { await refreshStorage(); render(); }
  else if (S.page === 'files' || S.page === 'backup' || Up.failed.length) render();
}
window.addEventListener('beforeunload', (e) => { if (Up.busy) e.preventDefault(); });

// ---------- finding out why it's slow ----------
async function lineSpeed(say) {
  // From this device to the server and back, without touching a drive.
  const block = new Blob([crypto.getRandomValues(new Uint8Array(65536))]);
  const blob = new Blob(Array(1600).fill(block));
  say('Testing the connection from this device');
  let t = performance.now();
  await sendPiece('/api/check/line', blob, () => {});
  const up = blob.size / (performance.now() - t) * 1000;
  t = performance.now();
  const down = (await (await fetch('/api/check/line')).arrayBuffer()).byteLength / (performance.now() - t) * 1000;
  return { up, down };
}

function slowCard() {
  const body = $('div', { class: 'stack' });
  const card = $('div', { class: 'card stack' }, $('h2', {}, 'Is it slow?'),
    $('p', { class: 'small muted' }, 'Tests this device\'s connection, then every drive, and says what it finds. Takes about two minutes and changes nothing. Best without a copy running.'), body);
  const show = (d) => {
    const lines = (d.line ? [{ level: d.line.up < 12e6 ? 'bad' : d.line.up < 40e6 ? 'warn' : 'ok',
      text: 'From this device: ' + size(d.line.up) + ' a second to the server, ' + size(d.line.down) + ' back.' + (d.line.up < 40e6 ? ' That is slow, so the Wi-Fi or the cable on this side holds copies back. Try it with a network cable.' : '') }] : []).concat(d.words || []);
    const report = JSON.stringify(d, null, 1);
    const box = $('textarea', { readOnly: true, rows: 6, hidden: true, 'aria-label': 'Full report' });
    body.replaceChildren(...lines.map((w) => $('p', { class: w.level === 'bad' ? 'error' : w.level === 'warn' ? 'practice' : '' }, w.text)),
      $('div', { class: 'row' }, start('Test again'), $('button', { class: 'btn', onclick: async (e) => {
        try { await navigator.clipboard.writeText(report); e.target.textContent = 'Copied'; }
        catch (ex) { box.value = report; box.hidden = false; box.select(); }
      } }, 'Copy the full report')), box);
  };
  const wait = async (line) => {
    for (;;) {
      const d = await api('GET', '/api/check');
      if (d.state !== 'working') return show({ ...d, line });
      if (!body.isConnected) return;
      body.replaceChildren($('p', { role: 'status' }, (d.step || 'Starting') + '…'));
      await new Promise((r) => setTimeout(r, 2000));
    }
  };
  const start = (label) => $('button', { class: 'btn', onclick: async () => {
    const say = (t) => body.replaceChildren($('p', { role: 'status' }, t + '…'));
    try {
      const line = await lineSpeed(say);
      await api('POST', '/api/check');
      say('Starting');
      await new Promise((r) => setTimeout(r, 2500));
      await wait(line);
    } catch (ex) { body.replaceChildren($('p', { class: 'error', role: 'alert' }, ex.message), start('Try again')); }
  } }, label);
  body.append(start('Find out why'));
  api('GET', '/api/check').then((d) => { if (d.state === 'working') wait(null); else if (d.state === 'done') show(d); }).catch(() => {});
  return card;
}

const isHosting = () => S.state && S.state.edition === 'hosting';
function brand() {
  return isHosting()
    ? $('div', { class: 'brand' }, nokazeMark(), $('span', {}, 'Kuraboshi', $('small', {}, 'Game hosting')))
    : $('div', { class: 'brand' }, $('img', { src: '/logo.svg', alt: '' }), 'Kuraboshi');
}

// ---------- start ----------
// Inside the apps, the app signs this page in and out.
const APP = (window.chrome && window.chrome.webview) || window.KuraDesktop || (window.KuraAndroid && { postMessage: () => window.KuraAndroid.signIn() });
let askedApp = 0;
async function boot() {
  S.state = await (await fetch('/api/state')).json();
  document.body.classList.toggle('hosting', isHosting());
  document.title = isHosting() ? 'Kuraboshi game hosting' : 'Kuraboshi';
  if (S.state.needs_setup) return door('setup');
  if (!S.state.me && APP && Date.now() - askedApp > 60000) { askedApp = Date.now(); APP.postMessage('sign-in'); }
  if (!S.state.me) return door('login');
  render();
}

// ---------- signed-out screens ----------
function door(kind, message) {
  const err = $('p', { class: 'error', role: 'alert', hidden: !message }, message || '');
  const name = $('input', { type: 'text', autocomplete: 'username', required: true });
  const code = $('input', { type: 'text', autocomplete: 'one-time-code', required: true, placeholder: 'ABCD-EFGH' });
  const needsCode = kind === 'claim' || (kind === 'setup' && S.state.needs_code);
  const pw = $('input', { type: 'password', required: true, autocomplete: kind === 'login' ? 'current-password' : 'new-password' });
  const words = {
    setup: [isHosting() ? 'Set up game hosting' : 'Set up Kuraboshi', 'Make the owner account. The owner can do everything and can never be removed.', 'Create owner'],
    login: ['Sign in', '', 'Sign in'],
    claim: ['Set your password', 'Use the one-time code you were given.', 'Set password and sign in'],
  }[kind];
  const form = $('form', {
    onsubmit: async (e) => {
      e.preventDefault();
      err.hidden = true;
      try {
        const body = { name: name.value, password: pw.value };
        if (needsCode) body.code = code.value;
        await api('POST', '/api/' + kind, body);
        await boot();
      } catch (ex) { err.textContent = ex.message; err.hidden = false; }
    },
  },
    brand(),
    $('h1', {}, words[0]),
    words[1] && $('p', { class: 'muted' }, words[1]),
    err,
    $('label', { class: 'field' }, $('span', {}, 'Name'), name),
    needsCode && $('label', { class: 'field' }, $('span', {}, kind === 'setup' ? 'Setup code, shown on the server\'s own screen' : 'One-time code'), code),
    $('label', { class: 'field' }, $('span', {}, kind === 'login' ? 'Password' : 'Password, at least 10 characters'), pw),
    $('button', { class: 'btn main', type: 'submit' }, words[2]),
    kind === 'login' && $('button', { class: 'btn link', type: 'button', onclick: () => door('claim') }, 'I have a one-time code'),
    kind === 'claim' && $('button', { class: 'btn link', type: 'button', onclick: () => door('login') }, 'Back to sign in'),
  );
  root.replaceChildren($('div', { class: 'door' }, form));
  name.focus();
}

// ---------- the app frame ----------
// Functions from minecraft.js and machines.js are looked up when a page opens, since those files load later.
const PAGES = [
  ['home', null, () => onPhone(), () => homePage()],
  ['files', 'Files', () => true, filesPage],
  ['backup', null, () => onPhone(), () => backupPage()],
  ['more', null, () => onPhone(), () => morePage()],
  ['trash', 'Trash bin', () => true, trashPage],
  ['plex', 'Plex', (p, me) => me.level === 'owner' && !S.state.pretend, () => plexPage()],
  ['servers', 'Hosting', (p) => (p.minecraft || p.machines) && S.state.minecraft, () => hostPage('games')],
  ['machines', null, (p) => p.machines && S.state.minecraft, () => hostPage('machines')],
  ['mcnew', null, (p) => (p.minecraft || p.machines) && S.state.minecraft, () => mcNew()],
  ['mcserver', null, (p) => p.minecraft && S.state.minecraft, () => mcServer()],
  ['machine', null, (p) => p.machines && S.state.machines, () => vmPage()],
  ['sites', null, (p, me) => me.level === 'owner' && S.state.minecraft, () => hostPage('sites')],
  ['site', null, (p, me) => me.level === 'owner' && S.state.minecraft, () => sitePage()],
  ['devices', 'Devices', (p) => p.devices, devicesPage],
  ['health', 'Drives and heat', (p) => p.health, healthPage],
  ['system', 'System', (p) => p.system, () => specsPage()],
  ['storage', 'Storage', (p, me) => me.level === 'owner' && !S.state.pretend, storagePage],
  ['updates', 'Updates', (p, me) => me.level === 'owner' && !S.state.pretend, updatesPage],
  ['users', 'Users', (p) => p.users, usersPage],
  ['levels', 'Permission levels', (p, me) => me.level === 'owner', levelsPage],
];

function go(page) { S.page = page; S.notice = null; render(); }

async function render() {
  const me = S.state.me;
  clearInterval(S.timer);
  const pages = (isHosting() ? HOSTING_PAGES : PAGES).filter((p) => p[2](me.perms, me));
  const page = pages.find((p) => p[0] === S.page) || pages[0];
  const label = (p) => (typeof p[1] === 'function' ? p[1](me) : p[1]);
  // A page with no label (one game server) lights up the menu entry it belongs under.
  const lit = label(page) ? page : pages.find((p) => p[0] === 'servers');
  const main = $('main', {});
  const st = S.state.storage;
  const side = $('div', { class: 'side' },
    brand(),
    $('nav', { 'aria-label': 'Pages' }, pages.filter(label).map((p) =>
      $('button', { 'aria-current': p === lit ? 'page' : null, onclick: () => go(p[0]) }, label(p)))),
    $('div', { class: 'foot' },
      !isHosting() && !st && $('div', { class: 'small', style: 'color: var(--warn)' }, 'Storage is not available'),
      !isHosting() && st && $('div', {},
        $('div', { style: 'font: 600 20px var(--display)' }, size(st.total - st.used) + ' free'),
        $('div', { class: 'bar', style: 'margin: 8px 0 6px' }, $('i', { style: 'width:' + Math.max(1, 100 * st.used / st.total) + '%' })),
        $('div', { class: 'small muted' }, size(st.used) + ' of ' + size(st.total) + ' used')),
      $('div', { class: 'row' },
        $('span', { class: 'small muted grow' }, me.name + ', ' + (isHosting() && me.level !== 'owner' ? 'customer' : LEVEL_WORDS[me.level].toLowerCase())),
        !APP && $('button', { class: 'btn link', onclick: async () => { await api('POST', '/api/logout'); boot(); } }, 'Sign out'))));
  if (S.state.pretend) {
    main.append($('p', { class: 'practice' },
      isHosting()
        ? 'Practice mode. The game servers are pretend: nothing is downloaded or started, and the players are made up. Backups and mod files are real files on this computer.'
        : 'Practice mode. The four drives and their temperatures are made up, and files are kept in a folder on this computer.'));
  }
  const body = $('div', { class: 'stack' }, $('p', { class: 'muted' }, 'Loading…'));
  main.append(body);
  if (onPhone()) { S.page = page[0]; root.replaceChildren(phoneFrame(main, page[0])); }
  else root.replaceChildren($('div', { class: 'app' }, side, main));
  try { body.replaceChildren(...(await page[3]()).filter(Boolean)); }
  catch (ex) { body.replaceChildren($('p', { class: 'error', role: 'alert' }, ex.message)); }
}

async function refreshStorage() { S.state = await (await fetch('/api/state')).json(); }
function fail(ex) { S.notice = { text: ex.message, bad: true }; render(); }
function noticeBar() {
  const n = S.notice;
  if (!n) return null;
  return $('div', { class: n.bad ? 'error row' : 'note row', role: n.bad ? 'alert' : 'status' },
    $('span', { class: 'grow' }, n.text),
    (n.actions || []).map(([label, fn]) => $('button', { class: 'btn', onclick: fn }, label)),
    $('button', { class: 'btn link', onclick: () => { S.notice = null; render(); } }, 'Close'));
}

// ---------- Files ----------
async function filesPage() {
  const me = S.state.me;
  if (!S.state.storage) {
    return [$('h1', {}, 'Files'), noticeBar(), $('div', { class: 'card stack' },
      $('h2', {}, 'The storage is not available yet'),
      $('p', { class: 'muted' }, me.level === 'owner' ? 'Pick the drives that will hold everyone\'s files. It takes about a minute.' : 'The owner still has to set it up, or it needs their attention.'),
      me.level === 'owner' && $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: () => go('storage') }, 'Open Storage'))];
  }
  if (!S.drive) {
    const { drives } = await api('GET', '/api/drives');
    return [
      $('h1', {}, 'Files'), noticeBar(),
      drives.length ? $('div', { class: 'cards' }, drives.map((d) =>
        $('button', { class: 'drive', disabled: d.away, onclick: () => { S.drive = d; S.path = ''; S.notice = null; render(); } },
          $('span', { style: 'color: var(--accent)' }, svg(ICON.folder)),
          $('b', {}, d.name),
          $('span', { class: 'small muted' }, d.away ? 'Not there right now' : size(d.used) + (d.mode === 1 ? ', view only' : '')))))
        : $('p', { class: 'muted' }, 'No drives have been picked for you yet. Ask the owner.'),
    ];
  }
  const { entries, mode } = await api('GET', '/api/files?' + q(S.drive.key, S.path));
  const canEdit = mode === 2;
  const parts = S.path ? S.path.split('/') : [];
  const open = (path) => { S.path = path; S.notice = null; render(); };
  const picker = $('input', {
    type: 'file', multiple: true, hidden: true,
    onchange: async () => {
      try {
        sendFiles([...picker.files], S.drive, S.path);
        picker.value = '';
      } catch (ex) { fail(ex); }
    },
  });
  const del = async (e) => {
    try {
      const { trash_id } = await api('POST', '/api/files/delete', { drive: S.drive.key, path: join(S.path, e.name) });
      S.notice = {
        text: e.name + ' moved to the trash bin.',
        actions: [
          me.perms.restore && ['Undo', async () => {
            try { await api('POST', '/api/trash/' + trash_id + '/restore'); S.notice = { text: e.name + ' is back.' }; render(); }
            catch (ex) { fail(ex); }
          }],
          ['Open trash bin', () => go('trash')],
        ].filter(Boolean),
      };
      render();
    } catch (ex) { fail(ex); }
  };
  return [
    $('div', { class: 'row' },
      $('h1', { class: 'grow' }, S.drive.name),
      S.path && folderSaver(S.drive.key, S.path),
      canEdit && $('button', {
        class: 'btn', onclick: async () => {
          const name = prompt('Name for the new folder');
          if (!name) return;
          try { await api('POST', '/api/files/folder', { drive: S.drive.key, path: join(S.path, name.trim()) }); render(); }
          catch (ex) { fail(ex); }
        },
      }, 'New folder'),
      canEdit && $('button', { class: 'btn main', onclick: () => picker.click() }, 'Upload'), picker),
    $('div', { class: 'crumbs', 'aria-label': 'Where you are' },
      $('button', { onclick: () => { S.drive = null; S.notice = null; render(); } }, 'Files'), '/',
      $('button', { onclick: () => open('') }, S.drive.name),
      parts.map((p, i) => ['/', $('button', { onclick: () => open(parts.slice(0, i + 1).join('/')) }, p)])),
    noticeBar(),
    !canEdit && $('p', { class: 'small muted' }, 'You can view and download here, but not change anything.'),
    onPhone() ? phoneFiles(entries, canEdit, open, del) : entries.length ? $('div', { class: 'scroll' }, $('table', {},
      $('thead', {}, $('tr', {}, $('th', {}, 'Name'), $('th', {}, 'Changed'), $('th', { class: 'num' }, 'Size'), $('th', {}, $('span', { style: 'position:absolute;left:-9999px' }, 'Actions')))),
      $('tbody', {}, entries.map((e) => $('tr', {},
        $('td', { class: 'name' }, e.dir
          ? $('button', { class: 'namelink', onclick: () => open(join(S.path, e.name)) }, '📁 ' + e.name)
          : e.name),
        $('td', { class: 'muted' }, when(e.changed)),
        $('td', { class: 'num muted' }, e.dir ? 'Folder' : size(e.size)),
        $('td', { class: 'num' },
          rowSaver(S.drive.key, join(S.path, e.name), e),
          canEdit && $('button', { class: 'icon-btn', 'aria-label': 'Delete ' + e.name, title: 'Move to trash bin', onclick: () => del(e) }, svg(ICON.bin))))))))
      : $('p', { class: 'muted' }, canEdit ? 'Nothing here yet. Use Upload to add files.' : 'Nothing here yet.'),
  ];
}

// ---------- Trash bin ----------
async function trashPage() {
  const me = S.state.me;
  const { items, keep_days } = await api('GET', '/api/trash');
  const shown = items.filter((i) => S.tab === 'all' || i.kind === S.tab);
  const tab = (key, label) => $('button', { 'aria-pressed': String(S.tab === key), onclick: () => { S.tab = key; render(); } }, label);
  const keepLabel = $('b', { class: 'big' }, keep_days + ' days');
  const side = [];
  if (me.perms.empty) {
    const slider = $('input', {
      type: 'range', min: 7, max: 90, value: keep_days, 'aria-label': 'Days to keep files in the trash bin',
      oninput: () => { keepLabel.textContent = slider.value + ' days'; },
      onchange: async () => { try { await api('PUT', '/api/settings', { keep_days: Number(slider.value) }); render(); } catch (ex) { fail(ex); } },
    });
    let armed = false;
    const emptyBtn = $('button', {
      class: 'btn danger', disabled: !items.length,
      onclick: async () => {
        if (!armed) { armed = true; emptyBtn.textContent = 'Yes, delete them for good'; warn.hidden = false; return; }
        try { await api('POST', '/api/trash/empty'); S.notice = { text: 'The trash bin is empty.' }; await refreshStorage(); render(); }
        catch (ex) { fail(ex); }
      },
    }, 'Empty the trash bin');
    const warn = $('p', { class: 'small', style: 'color: var(--bad)', hidden: true, role: 'alert' }, 'This can\'t be undone. Press again to go ahead.');
    side.push($('div', { class: 'card stack' },
      $('h2', {}, 'Keep files for'), keepLabel, slider,
      $('p', { class: 'small muted' }, 'After that they are removed for good. Making this shorter removes older items right away.')),
    $('div', { class: 'card stack' }, emptyBtn, warn));
  } else {
    side.push($('div', { class: 'card stack' }, $('h2', {}, 'Kept for ' + keep_days + ' days'),
      $('p', { class: 'small muted' }, 'After that, files are removed for good.')));
  }
  side.push($('p', { class: 'small muted' }, 'The trash bin is not a backup. It sits on the same drives as everything else.'));
  const table = shown.length ? $('div', { class: 'scroll' }, $('table', {},
    $('thead', {}, $('tr', {}, $('th', {}, 'Name'), $('th', {}, 'From'), $('th', {}, 'What happened'), $('th', { class: 'num' }, 'Days left'), $('th', { class: 'num' }, 'Size'), $('th', {}, ''))),
    $('tbody', {}, shown.map((i) => $('tr', {},
      $('td', { class: 'name' }, (i.is_dir ? '📁 ' : '') + i.name),
      $('td', { class: 'muted' }, i.drive_name + (i.path.includes('/') ? ' / ' + i.path.split('/').slice(0, -1).join(' / ') : '')),
      $('td', { class: 'muted what' }, (i.kind === 'old' ? 'Older copy, replaced by ' : 'Deleted by ') + i.who + ', ' + when(i.at)),
      $('td', { class: 'num', style: i.days_left <= 3 ? 'color: var(--warn)' : null }, String(i.days_left)),
      $('td', { class: 'num muted' }, size(i.size)),
      $('td', { class: 'num' }, me.perms.restore && $('button', {
        class: 'btn blue', 'aria-label': 'Restore ' + i.name,
        onclick: async () => {
          try {
            const r = await api('POST', '/api/trash/' + i.id + '/restore');
            S.notice = { text: i.kind === 'old' ? 'Older copy placed next to the current file as "' + r.path.split('/').pop() + '".' : i.name + ' is back in ' + i.drive_name + '.' };
            render();
          } catch (ex) { fail(ex); }
        },
      }, 'Restore')))))))
    : $('p', { class: 'muted' }, items.length ? 'Nothing of that kind in the trash bin.' : 'The trash bin is empty.');
  return [
    $('h1', {}, 'Trash bin'),
    $('p', { class: 'muted' }, 'Deleted files and older copies of files that were replaced.'),
    noticeBar(),
    $('div', { class: 'two' },
      $('div', { class: 'stack' }, $('div', {}, $('div', { class: 'tabs', role: 'group', 'aria-label': 'Show' }, tab('all', 'Everything'), tab('deleted', 'Deleted'), tab('old', 'Older copies'))), table),
      $('div', { class: 'stack' }, side)),
  ];
}

// ---------- Drives and heat ----------
async function healthPage() {
  const me = S.state.me;
  const h = await api('GET', '/api/health');
  const known = h.disks.filter((d) => d.temp != null);
  const top = known.length ? known.reduce((a, b) => (b.temp > a.temp ? b : a)) : null;
  const limitLabel = $('b', { class: 'big' }, h.limit + '°');
  const quiet = h.disks.length - known.length;
  const pieces = [
    $('h1', {}, !h.disks.length ? 'No storage drives found' : !top ? 'Drive temperatures are not available'
      : h.stage === 'hot' ? top.name + ' is too hot' : h.stage === 'warm' ? top.name + ' is getting warm' : quiet ? 'Drives that report are below the limit' : 'All drives are below the limit'),
    noticeBar(),
  ];
  if (h.stage === 'hot') {
    pieces.push($('p', { class: 'error', role: 'alert' }, S.state.pretend
      ? 'The real server would have shut itself down safely at this point. Practice mode only records it.'
      : 'The server is shutting down safely.'));
  }
  if (h.pool.health && h.pool.health !== 'ONLINE') {
    // A drive that has vanished only has an internal number, so point to the ones that still work instead.
    const lost = (h.pool.members || []).filter((m) => m.state !== 'ONLINE').map((m) => (/^\d+$/.test(m.name) ? 'a drive that can\'t be found any more' : m.name + ' (' + m.state.toLowerCase() + ')'));
    const serials = h.disks.map((d) => d.serial).filter(Boolean).join(', ');
    pieces.push($('p', { class: 'error', role: 'alert' }, 'The storage has a problem: ' + h.pool.health.toLowerCase() + '. '
      + (lost.length ? 'Not working: ' + lost.join(', ') + '. Drives found right now have serials ' + serials + '. ' : '') + (h.pool.health === 'DEGRADED' ? 'Your files are still here, but another failed drive could lose them. Replace it soon.' : '')));
  }
  if (h.disks.length && quiet) {
    pieces.push($('p', { class: 'practice' }, quiet + (quiet === 1 ? ' drive is' : ' drives are') + ' not reporting a temperature, so the safe shutdown can\'t watch ' + (quiet === 1 ? 'it.' : 'them.')));
  }
  const facts = (d) => ['Health: ' + d.health, d.model, d.serial && 'Serial ' + d.serial, d.hours != null && d.hours.toLocaleString() + ' hours on'].filter(Boolean);
  pieces.push($('div', { class: 'disks' }, h.disks.map((d) => $('div', { class: 'disk ' + d.state },
    $('span', { class: 'muted' }, d.name),
    $('span', { class: 't' }, d.temp == null ? '–' : d.temp + '°'),
    $('div', { class: 'bar' }, $('i', { style: 'width:' + (d.temp == null ? 0 : Math.min(100, Math.max(4, 100 * (d.temp - 20) / (d.limit - 20)))) + '%' })),
    (d.state === 'hot' || d.state === 'warm') && $('b', { class: 'small', style: 'color: var(--warn)' }, d.state === 'hot' ? 'At the limit' : 'Warning level'),
    facts(d).map((f) => $('span', { class: 'small muted', style: 'overflow-wrap: anywhere' }, f))))));
  const right = [];
  const limitCard = $('div', { class: 'card stack' }, $('h2', {}, 'Shut down safely at'), limitLabel);
  const warmer = h.disks.filter((d) => d.limit !== h.limit);
  if (me.perms.heat) {
    const slider = $('input', {
      type: 'range', min: 45, max: 60, value: h.limit, 'aria-label': 'Temperature that shuts the server down',
      oninput: () => { limitLabel.textContent = slider.value + '°'; },
      onchange: async () => { try { await api('PUT', '/api/settings', { heat_limit: Number(slider.value) }); render(); } catch (ex) { fail(ex); } },
    });
    limitCard.append(slider);
  }
  limitCard.append($('p', { class: 'small muted' }, 'A warning is recorded at ' + h.pause_at + '°, five degrees below the limit.'
    + (warmer.length ? ' M.2 drives are built to run warmer, so they have their own limit: ' + [...new Set(warmer.map((d) => d.limit + '°'))].join(', ') + '.' : '')));
  right.push(limitCard);
  if (S.state.pretend && me.level === 'owner') {
    const heat = (extra) => async () => { try { await api('POST', '/api/pretend/heat', { drive: 2, extra }); render(); } catch (ex) { fail(ex); } };
    right.push($('div', { class: 'card stack' }, $('h2', {}, 'Try the alerts'),
      $('p', { class: 'small muted' }, 'Practice mode only. Changes the made-up temperature of Drive 3.'),
      $('button', { class: 'btn', onclick: heat(6) }, 'Warm it up'),
      $('button', { class: 'btn', onclick: heat(14) }, 'Overheat it'),
      $('button', { class: 'btn', onclick: heat(0) }, 'Cool it down')));
  }
  if (me.perms.restart && !S.state.pretend) {
    const power = (label, sure, action, text) => {
      let armed = false;
      const b = $('button', { class: 'btn', onclick: async () => {
        if (!armed) { armed = true; b.textContent = sure; return; }
        try { await api('POST', '/api/power', { action }); S.notice = { text }; render(); } catch (ex) { fail(ex); }
      } }, label);
      return b;
    };
    right.push($('div', { class: 'card stack' }, $('h2', {}, 'Power'),
      power('Restart the server', 'Yes, restart now', 'restart', 'Restarting. This page works again in a few minutes.'),
      power('Shut down safely', 'Yes, shut down now', 'shutdown', 'Shutting down. Press the server\'s power button to start it again.')));
  }
  const log = $('div', { class: 'card stack' }, $('h2', {}, 'Drive log'),
    h.events.length ? $('table', {}, $('tbody', {}, h.events.map((e) => $('tr', {}, $('td', { class: 'muted', style: 'white-space: nowrap' }, when(e.at)), $('td', {}, e.text)))))
      : $('p', { class: 'muted' }, 'Nothing has happened yet.'));
  pieces.push($('div', { class: 'two' }, log, $('div', { class: 'stack' }, right)));
  if (!S.state.pretend) pieces.push(slowCard());
  pieces.push($('button', { class: 'btn', style: 'align-self: flex-start', onclick: () => render() }, 'Check drives now'));
  return pieces;
}

// ---------- Storage (real server only) ----------
const LAYOUTS = [
  ['raidz1', 'One drive can fail', (n) => n >= 3 && n <= 8, (sizes, small) => small * (sizes.length - 1), 'Most space. Any one drive can fail without losing files.'],
  ['pairs', 'Mirrored pairs', (n) => n >= 4 && n % 2 === 0, (sizes, small) => small * sizes.length / 2, 'Faster, with less space. One drive in each pair can fail.'],
  ['raidz2', 'Two drives can fail', (n) => n >= 4 && n <= 12, (sizes, small) => small * (sizes.length - 2), 'Any two drives can fail without losing files.'],
  ['mirror', 'Mirror', (n) => n === 2 || n === 3, (sizes, small) => small, 'Every drive holds the same files.'],
  ['single', 'No protection', (n) => n === 1, (sizes, small) => small, 'If this drive fails, everything on it is lost.'],
];
// Pick drives and how they protect each other. Used for the main storage and for extra pools.
function poolPicker(disks, row, make_it, name) {
  // Only empty drives start out ticked. One that holds something has to be picked on purpose.
  // An M.2 drive beside a set of other drives is better used by itself, so it isn't ticked either.
  const empty = disks.filter((d) => !d.problem && !d.in_use && !d.holds.length);
  const slower = empty.filter((d) => !d.m2);
  const picked = new Set((slower.length > 1 ? slower : empty).map((d) => d.id));
  let layout = null;
  const out = $('div', { class: 'card stack' });
  const draw = () => {
    const chosen = disks.filter((d) => picked.has(d.id));
    const small = Math.min(...chosen.map((d) => d.size));
    const fits = LAYOUTS.filter((l) => l[2](chosen.length));
    if (!fits.some((l) => l[0] === layout)) layout = fits.length ? fits[0][0] : null;
    const uneven = chosen.length > 1 && chosen.some((d) => d.size > small * 1.05);
    const word = $('input', { type: 'text', autocomplete: 'off', 'aria-label': 'Type ERASE to confirm', oninput: () => { make.disabled = word.value !== 'ERASE'; } });
    const make = $('button', { class: 'btn danger', disabled: true, onclick: async () => {
      make.disabled = true; make.textContent = 'Setting up, this takes a minute…';
      try { await make_it({ layout, disks: chosen.map((d) => d.id), confirm: word.value }); } catch (ex) { fail(ex); }
    } }, 'Erase these drives and set up');
    out.replaceChildren(...(fits.length ? [
      name, $('h2', {}, 'How to protect the files'),
      ...fits.map((l) => $('button', { class: 'pick', 'aria-pressed': String(l[0] === layout), onclick: () => { layout = l[0]; draw(); } },
        $('span', {}, $('b', {}, l[1] + ', about ' + size(l[3](chosen, small) * 0.96)), $('br'), $('span', { class: 'small muted' }, l[4])))),
      uneven && $('p', { class: 'practice' }, 'These drives aren\'t the same size. Each one only counts for as much as the smallest, ' + size(small) + '.'),
      $('p', { style: 'color: var(--bad)' }, 'Everything on the ' + chosen.length + (chosen.length === 1 ? ' picked drive' : ' picked drives') + ' will be erased for good.'),
      $('label', { class: 'field' }, $('span', {}, 'Type ERASE to confirm'), word), make]
      : [$('p', { class: 'muted' }, chosen.length ? 'No layout fits that number of drives.' : 'Pick at least one drive.')]).filter(Boolean));
  };
  draw();
  const list = disks.map((d) => { const box = $('input', { type: 'checkbox', checked: picked.has(d.id), disabled: !!d.problem || d.in_use, 'aria-label': 'Use ' + d.model + ', serial ' + d.serial,
    onchange: () => { if (box.checked) picked.add(d.id); else picked.delete(d.id); draw(); } }); return row(d, box); });
  return { list, out };
}

const HEALTH_WORDS = { ONLINE: 'Working normally', DEGRADED: 'A drive has failed. Files are safe for now', SUSPENDED: 'Stopped: its drives don\'t answer', FAULTED: 'Not working', UNAVAIL: 'Not working' };
const zpoolOf = (id) => ({ main: 'kura', fast: 'kurafast' }[id] || 'kurapool' + id);
const act2 = async (fn, text) => { try { await fn(); await refreshStorage(); S.notice = text ? { text } : null; render(); } catch (ex) { fail(ex); } };

function poolCard(st, p, row) {
  const on = st.drives.filter((d) => ((st.pools.drives[d.key] || {}).pool || 'main') === p.id);
  const clouds = Object.values(st.pools.sites || {}).filter((s) => s.pool === p.id).map((s) => s.name);
  const layout = LAYOUTS.find((l) => l[0] === p.layout);
  const word = $('input', { type: 'text', autocomplete: 'off', placeholder: 'ERASE', 'aria-label': 'Type ERASE to let ' + p.name + ' go' });
  const go_ = $('button', { class: 'btn danger', onclick: () => act2(() => api('DELETE', '/api/pools/' + p.id + '?confirm=' + encodeURIComponent(word.value)), p.name + ' is gone.') }, 'Let it go');
  return $('div', { class: 'card stack' }, $('div', { class: 'row' }, p.for === 'cloud' && cloudTile(), $('h2', { class: 'grow' }, p.name), p.for === 'cloud' && $('span', { class: 'pill' }, 'Only for Kuraboshi Cloud')),
    p.missing ? $('p', { class: 'error', role: 'alert' }, 'This pool isn\'t there. Turn the server off, check its drives and cables, and start it again. Nothing is lost by waiting.')
      : [$('p', { style: 'font-weight: 600; color: ' + (p.health === 'ONLINE' ? 'var(--accent)' : 'var(--warn)') }, HEALTH_WORDS[p.health] || p.health),
        meter('Used', size(p.used) + ' of ' + size(p.size), p.size ? p.used / p.size : 0), layout && $('p', { class: 'small muted' }, layout[1] + '. ' + layout[4])],
    st.disks.filter((d) => d.pool === zpoolOf(p.id)).map((d) => row(d, null)),
    p.for === 'cloud' ? $('p', { class: 'small muted' }, clouds.length ? 'Holds the accounts, files and nightly copy of ' + clouds.join(', ') + '. Nothing else on this server uses it.'
      : 'Nothing is on it yet. New Kuraboshi Cloud websites use it by themselves. To move one that is there already, open it under Hosting, then Settings.')
      : $('p', { class: 'small muted' }, on.length ? 'Shared drives here: ' + on.map((d) => d.name).join(', ') + '.' : 'No shared drives here yet.'),
    !['main', 'fast'].includes(p.id) && (p.missing || (!on.length && !clouds.length)) && $('details', {}, $('summary', {}, 'Let this pool go'), $('div', { class: 'stack', style: 'margin-top: 12px' },
      $('p', { class: 'small', style: 'color: var(--bad)' }, p.missing ? 'Only if its drives are really lost. Everything that was on it' + (on.length ? ', ' + on.map((d) => d.name).join(', ') + ',' : '') + ' is then gone for good.' + (clouds.length ? ' That includes every file and account of ' + clouds.join(', ') + '.' : '') : 'Frees its drives for something else. Everything on them is erased.'), word, go_)));
}

function sharedDrives(st) {
  const m = st.pools.move, pools = st.pools.pools.filter((p) => !p.missing && p.for !== 'cloud');
  const site = /^site:/.test(m.key || '');      // what Kuraboshi Cloud saves, not a shared drive
  const poolName = (id) => (st.pools.pools.find((p) => p.id === id) || {}).name || 'A pool that is gone';
  if (m.state === 'working') S.timer = setInterval(async () => {
    try { const now = (await api('GET', '/api/storage')).pools.move; if (now.state !== m.state || now.step !== m.step) render(); } catch (e) { /* next time */ }
  }, 4000);
  const f = { name: '', pool: 'main' };
  const name = $('input', { type: 'text', maxLength: 30, placeholder: 'For example, Work', 'aria-label': 'Name for the new shared drive', oninput: () => { f.name = name.value; } });
  const options = (skip) => pools.filter((p) => p.id !== skip).map((p) => [p.id, p.name + ', ' + size(p.free != null ? p.free : p.size - p.used) + ' free']);
  return $('div', { class: 'card stack' }, $('h2', {}, 'Shared drives'),
    $('p', { class: 'small muted' }, 'These are what people see under Files and in File Explorer. Each lives on one pool, and you pick who can open it under Users.'),
    m.error && $('p', { class: 'error', role: 'alert' }, m.error),
    m.state === 'interrupted' && site && $('p', { class: 'small muted', role: 'status' }, 'Moving the files of ' + m.name + ' was interrupted. It goes on by itself in a minute. Nothing is lost.'),
    m.state === 'interrupted' && !site && $('div', { class: 'error row' }, $('span', { class: 'grow' }, 'Moving ' + m.name + ' was interrupted. Nothing is lost.'),
      $('button', { class: 'btn', onclick: () => act2(() => api('POST', '/api/drives/' + m.key + '/move', { pool: m.to })) }, 'Go on')),
    st.drives.map((d) => {
      const at = st.pools.drives[d.key] || { pool: 'main', here: true };
      const moving = m.state === 'working' && m.key === d.key;
      const others = options(at.pool);
      const more = $('div', { class: 'row', hidden: true, style: 'flex-basis: 100%' });
      const show = () => {
        let to = others[0][0];
        more.hidden = !more.hidden;
        more.replaceChildren($('div', { class: 'grow' }, pick('Move ' + d.name + ' to', others, to, (x) => { to = x; })),
          $('button', { class: 'btn blue', onclick: () => act2(() => api('POST', '/api/drives/' + d.key + '/move', { pool: to }), null) }, 'Move it'));
      };
      return $('div', { class: 'row', style: 'background: var(--card2); border-radius: 14px; padding: 12px 14px' },
        $('span', { class: 'grow' }, $('b', {}, d.name), $('br'), $('span', { class: 'small muted' }, moving ? 'Moving to ' + poolName(m.to) + ': ' + (m.step || '').toLowerCase() + '…'
          : poolName(at.pool) + (at.here === false && m.key !== d.key ? ', not there right now' : d.used != null ? ', ' + size(d.used) : ''))),
        m.state !== 'working' && at.here !== false && others.length > 0 && $('button', { class: 'btn', 'aria-label': 'Move ' + d.name, onclick: show }, 'Move'),
        d.own && m.state !== 'working' && at.here !== false && twoStep('Remove', 'Yes, remove it', () => act2(() => api('DELETE', '/api/drives/' + d.key), d.name + ' is removed.'), 'btn link'), more);
    }),
    m.state === 'working' && site && $('p', { class: 'small muted', role: 'status' }, 'Moving the files of ' + m.name + ' to ' + poolName(m.to) + ': ' + (m.step || '').toLowerCase() + '. The website is off until this is done. Shared drives keep working, but can\'t be moved meanwhile.'),
    m.state === 'working' && !site && $('p', { class: 'small muted', role: 'status' }, 'Nobody can open it until this is done. The others keep working. A lot of data can take hours.'),
    $('form', { class: 'stack', onsubmit: (e) => { e.preventDefault(); act2(() => api('POST', '/api/drives', f), f.name.trim() + ' is added. Pick who can open it under Users.'); } },
      $('b', {}, 'Add a shared drive'), name, pick('On which pool', options(), f.pool, (x) => { f.pool = x; }), $('button', { class: 'btn blue', type: 'submit', style: 'align-self: flex-start' }, 'Add it')));
}

function morePools(st, row) {
  const free = st.disks.filter((d) => !d.in_use);
  if (!free.length) return $('div', { class: 'card stack' }, $('h2', {}, 'Another pool'), $('p', { class: 'small muted' }, 'Every drive is in use. Put more drives in the server to make another pool with its own protection.'));
  if (!S.newPool) return $('div', { class: 'card stack' }, $('h2', {}, 'Another pool'), $('p', { class: 'small muted' }, free.length + (free.length === 1 ? ' drive isn\'t' : ' drives aren\'t') + ' used yet. A pool of its own has its own space and protection, separate from the main storage.'),
    $('button', { class: 'btn', style: 'align-self: flex-start', onclick: () => { S.newPool = true; render(); } }, 'Make another pool'));
  const name = $('input', { type: 'text', maxLength: 30, placeholder: 'For example, Archive', 'aria-label': 'Name for the pool' });
  const cloud = $('input', { type: 'checkbox' });
  const { list, out } = poolPicker(free, row, async (body) => {
    await api('POST', '/api/pools', { ...body, name: name.value, cloud: cloud.checked }); S.newPool = false;
    await refreshStorage(); S.notice = { text: name.value.trim() + (cloud.checked ? ' is ready. New Kuraboshi Cloud websites use it by themselves. Move one that is there already under its Settings.' : ' is ready. Now add a shared drive to it, or move one there.') }; render();
  }, $('div', { class: 'stack' }, $('label', { class: 'field' }, $('span', {}, 'Name of the pool'), name),
    $('label', { class: 'row', style: 'min-height: 44px; flex-wrap: nowrap' }, cloud, cloudTile(), $('span', {}, 'Only for Kuraboshi Cloud', $('br'), $('span', { class: 'small muted' }, 'Your customers\' files go here, and no shared drive can use it.')))));
  return $('div', { class: 'stack' }, $('div', { class: 'card stack' }, $('div', { class: 'row' }, $('h2', { class: 'grow' }, 'Another pool'), $('button', { class: 'btn link', onclick: () => { S.newPool = false; render(); } }, 'Cancel')), list), out);
}

function fastCard(st, row) {
  const f = st.fast, state = f.state || 'off';
  const send = (action, text, more) => async () => {
    try { await api('POST', '/api/storage/fast', { action, ...more }); S.notice = text ? { text } : null; render(); } catch (ex) { fail(ex); }
  };
  if (state === 'working' || f.copying) S.timer = setInterval(async () => {
    try { const now = (await api('GET', '/api/storage')).fast; if (now.state !== f.state || now.step !== f.step || now.copying !== f.copying) render(); } catch (e) { /* next time */ }
  }, 4000);
  const copied = f.copied_at ? 'Last copied to the main storage: ' + when(f.copied_at).toLowerCase() + '.' : 'Not copied to the main storage yet.';
  const card = (...kids) => $('div', { class: 'card stack' }, $('h2', {}, 'Fast space for game servers and machines'), ...kids);
  if (state === 'working') return card($('p', { role: 'status' }, (f.step || 'Working on it') + '…'), $('p', { class: 'small muted' }, 'Game servers and machines are stopped until this is done. Your files keep working. With a lot of data this can take hours.'));
  if (state === 'interrupted') return card($('p', { class: 'error', role: 'alert' }, 'This was interrupted. Nothing is lost.' + (f.error ? ' ' + f.error : '')), $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: send('again') }, 'Go on'));
  if (state === 'missing') return card(
    $('p', { class: 'error', role: 'alert' }, 'The fast drive (' + (f.model || 'M.2') + ') isn\'t there. Turn the server off and check that it is seated, or bring back the last copy.'),
    $('p', { class: 'small muted' }, copied + ' Anything newer is only on the fast drive. The copy then runs from the main storage, and you can make fast space on a new drive later.'),
    f.copied_at && twoStep('Bring back the last copy', 'Yes, go on without the fast drive', send('recover'), 'btn danger'));
  if (state === 'on') return card(
    $('p', { style: 'color: var(--accent); font-weight: 600' }, 'On, ' + size(f.size - f.used) + ' free of ' + size(f.size)),
    st.disks.filter((d) => d.pool === 'kurafast').map((d) => row(d, null)),
    (() => { const on = st.drives.filter((d) => (st.pools.drives[d.key] || {}).pool === 'fast').map((d) => d.name); return on.length > 0 && $('p', { class: 'small muted' }, 'Shared drives here too: ' + on.join(', ') + '. They are in the nightly copy.'); })(),
    f.error && $('p', { class: 'error', role: 'alert' }, f.error),
    f.copy_error && $('p', { class: 'error', role: 'alert' }, 'The last copy didn\'t work: ' + f.copy_error),
    $('p', { class: 'small muted' }, 'This drive has no protection of its own, so everything on it is copied to the main storage every night. ' + copied),
    f.copying ? $('p', { class: 'muted', role: 'status' }, 'Copying now…')
      : $('div', { class: 'row' }, $('button', { class: 'btn', onclick: send('copy') }, 'Copy now'),
        twoStep('Stop using it', 'Yes, move everything back', send('off'), 'btn')));
  const free = st.disks.filter((d) => !d.in_use && !d.problem);
  if (!free.length) return card($('p', { class: 'small muted' }, 'With one more drive, best an M.2, game servers and machines can run from it and be a lot quicker. No unused drive was found.'));
  let chosen = free.length === 1 ? free[0].id : null;
  const word = $('input', { type: 'text', autocomplete: 'off', 'aria-label': 'Type ERASE to confirm', oninput: () => check() });
  const go_ = $('button', { class: 'btn danger', disabled: true, onclick: () => send('on', null, { disk: chosen, confirm: word.value })() }, 'Erase it and make fast space');
  const check = () => { go_.disabled = !chosen || word.value !== 'ERASE'; };
  return card(f.error && $('p', { class: 'error', role: 'alert' }, 'It didn\'t work, and everything is as it was: ' + f.error),
    $('p', { class: 'muted' }, 'Game servers and machines run a lot quicker from an M.2 drive. They move there, and are copied back to the main storage every night, because one drive alone has no protection.'),
    free.map((d) => row(d, $('input', { type: 'radio', name: 'fast', checked: d.id === chosen, 'aria-label': 'Use ' + d.model + ', serial ' + d.serial, onchange: () => { chosen = d.id; check(); } }))),
    $('p', { style: 'color: var(--bad)' }, 'Everything on that drive will be erased for good. Game servers and machines stop while things move.'),
    $('label', { class: 'field' }, $('span', {}, 'Type ERASE to confirm'), word), go_);
}
async function storagePage() {
  const st = await api('GET', '/api/storage');
  const row = (d, box) => $('label', { class: 'row', style: 'background: var(--card2); border-radius: 14px; padding: 12px 14px; flex-wrap: nowrap' }, box,
    $('span', { class: 'grow' }, $('b', {}, d.model + ', ' + size(d.size)), $('br'),
      $('span', { class: 'small muted' }, 'Serial ' + (d.serial || 'unknown') + (d.temp != null ? ', ' + d.temp + '°' : '') + ', health: ' + d.health.toLowerCase()),
      d.problem ? $('div', { class: 'small', style: 'color: var(--bad)' }, 'Can\'t be used: ' + d.problem)
        : d.holds.length > 0 && !d.in_use && $('div', { class: 'small', style: 'color: var(--warn)' }, 'Now holds: ' + d.holds.join(', '))));
  if (st.pool.state === 'ready') {
    return [$('h1', {}, 'Storage'), noticeBar(),
      !st.ready && $('p', { class: 'error', role: 'alert' }, 'The drives are joined, but the storage didn\'t open. Restart the server from Drives and heat.'),
      $('div', { class: 'two', style: 'grid-template-columns: repeat(auto-fit, minmax(min(100%, 380px), 1fr))' },
        $('div', { class: 'stack' }, st.pools.pools.filter((p) => p.id !== 'fast').map((p) => poolCard(st, p, row)), st.pool.note && $('p', { class: 'small muted' }, st.pool.note), morePools(st, row)),
        $('div', { class: 'stack' }, sharedDrives(st), fastCard(st, row),
          $('div', { class: 'card stack' }, $('h2', {}, 'This is not a backup'),
            $('p', { class: 'small muted' }, 'It protects you when a drive fails. It does not help if the whole server is lost or stolen. Keep a second copy of what matters somewhere else.'))))];
  }
  const { list, out } = poolPicker(st.disks, row, async (body) => {
    await api('POST', '/api/storage/create', body);
    await refreshStorage(); S.notice = { text: 'The storage is ready. You can add files now.' }; S.page = 'files'; render();
  });
  return [
    $('div', {}, $('h1', {}, 'Set up the storage'), $('p', { class: 'muted' }, 'Pick the drives that will hold everyone\'s files. They work together as one. Drives that already hold something are not ticked. An M.2 drive can become fast space for game servers and machines afterwards, so leave it out here.')),
    noticeBar(),
    st.pool.state === 'found' && $('div', { class: 'note row' }, $('span', { class: 'grow' }, 'These drives hold storage from an earlier Kuraboshi install. You can connect it with its files as they are.'),
      $('button', { class: 'btn blue', onclick: async () => {
        try { await api('POST', '/api/storage/use'); await refreshStorage(); S.notice = { text: 'Your earlier storage is connected.' }; S.page = 'files'; render(); } catch (ex) { fail(ex); }
      } }, 'Use it')),
    $('div', { class: 'two' },
      $('div', { class: 'card stack' }, $('h2', {}, st.disks.length + (st.disks.length === 1 ? ' drive found' : ' drives found')),
        st.disks.length ? list
          : $('p', { class: 'muted' }, 'No drives besides the one Kuraboshi runs from. Check the cables, then restart.'),
        $('button', { class: 'btn', style: 'align-self: flex-start', onclick: () => render() }, 'Look again')), out)];
}

// ---------- Devices ----------
const APPS = '/api/apps/';
const LATER = 'Not on this server yet. It comes by itself, usually within an hour.';
const get = (here, file, text, label) => !here.includes(file) ? $('p', { class: 'muted' }, LATER) : $('a', { download: file, class: 'btn', style: 'align-self: flex-start; display: inline-flex; align-items: center; text-decoration: none', href: APPS + file, 'aria-label': label }, text);
// The one for the computer you're looking from comes first
const computerCards = (here) => {
  const card = (name, ...inside) => $('div', { class: 'card stack' }, $('h2', {}, name), ...inside);
  const cards = {
    Win: card('Windows app', $('p', { class: 'small muted' }, 'For Windows 10 and 11. Opens this page and adds the network drives, at home and away.'),
      get(here, 'Kuraboshi-Windows-Setup.exe', 'Download', 'Download for Windows'), $('p', { class: 'small muted' }, 'Connect it for the first time at home.')),
    Mac: card('Mac app', $('p', { class: 'small muted' }, 'For macOS 13 and newer. Opens this page and adds the network drives, at home and away.'),
      here.some((f) => f.includes('-Mac-')) ? $('div', { class: 'row' }, get(here, 'Kuraboshi-Mac-Intel.zip', 'Mac with Intel'), get(here, 'Kuraboshi-Mac-Apple.zip', 'Mac with M chip')) : $('p', { class: 'muted' }, LATER),
      $('p', { class: 'small muted' }, 'Apple menu, About This Mac says which one you have. The first time, your Mac says it can\'t check the app. Press Done, open System Settings, Privacy & Security, and choose Open Anyway.')),
    Linux: card('Linux app', $('p', { class: 'small muted' }, 'For 64-bit PCs. Opens this page and adds the network drives, at home and away.'),
      get(here, 'Kuraboshi-Linux.AppImage', 'Download', 'Download for Linux'), $('p', { class: 'small muted' }, 'Right-click the file, open Properties, allow it to run as a program, then open it. It adds itself to your apps.')),
  };
  const mine = /Android/.test(navigator.userAgent) ? '' : Object.keys(cards).find((k) => navigator.userAgent.includes(k)) || '';
  return Object.keys(cards).sort((a, b) => (b === mine) - (a === mine)).map((k) => cards[k]);
};
async function devicesPage() {
  const me = S.state.me;
  const owner = me.level === 'owner' && !S.state.pretend;
  const [{ devices, apps }, r] = await Promise.all([api('GET', '/api/devices'), owner ? api('GET', '/api/remote') : null]);
  const set = (action, text) => async () => {
    try { await api('POST', '/api/remote', { action }); S.notice = text ? { text } : null; render(); } catch (ex) { fail(ex); }
  };
  const busy = r && [r.drives.state, r.away.state].some((s) => s === 'installing' || s === 'sign-in');
  // Look again by itself while something is being set up. render() stops the timer.
  if (busy) S.timer = setInterval(async () => {
    try {
      const now = await api('GET', '/api/remote');
      if (JSON.stringify(now) !== JSON.stringify(r)) render();
    } catch (ex) { /* try again next time */ }
  }, 4000);
  const turnOff = (label, action, text) => {
    let armed = false;
    const b = $('button', { class: 'btn', style: 'align-self: flex-start', onclick: (e) => { if (!armed) { armed = true; b.textContent = 'Yes, turn it off'; return null; } return set(action, text)(e); } }, label);
    return b;
  };
  const problem = (p) => p.state === 'failed' && $('p', { class: 'error', role: 'alert' }, 'It didn\'t work: ' + p.error);
  const cards = [];
  if (r) {
    const d = r.drives, a = r.away;
    cards.push($('div', { class: 'card stack' }, $('h2', {}, 'Network drives'),
      $('p', { class: 'muted' }, 'Lets the apps for Windows, Mac and Linux show Kuraboshi\'s drives beside the computer\'s own. Each person only sees the drives you picked for them.'),
      problem(d),
      d.state === 'on' ? [$('p', { style: 'color: var(--accent); font-weight: 600' }, 'On'), turnOff('Turn off', 'drives-off', 'Network drives are off.')]
        : d.state === 'installing' ? $('p', { class: 'muted', role: 'status' }, 'Setting up. This can take a few minutes.')
          : $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: set('drives-on') }, 'Turn on network drives')));
    const days = a.expires ? Math.round((new Date(a.expires) - Date.now()) / 86400000) : null;
    cards.push($('div', { class: 'card stack' }, $('h2', {}, 'Away from home'),
      $('p', { class: 'muted' }, 'A private, encrypted connection through Tailscale. Only devices signed in to your Tailscale account can use it, and no port is opened on your router.'),
      problem(a),
      a.state === 'on' ? [
        $('p', { style: 'color: var(--accent); font-weight: 600' }, a.online === false ? 'On, but not connected right now' : 'On'),
        $('p', { class: 'small muted mono' }, [a.ip, a.name].filter(Boolean).join('  ')),
        days != null && $('p', { class: days < 30 ? 'practice' : 'small muted' }, 'This sign-in runs out in ' + days + ' days, and then you can\'t reach the server from outside. To stop that, open the Tailscale machines page, choose the menu beside kuraboshi, then Disable key expiry.'),
        $('a', { href: 'https://login.tailscale.com/admin/machines', target: '_blank', rel: 'noopener' }, 'Open the Tailscale machines page'),
        turnOff('Turn off', 'away-off', 'Access from outside is off.')]
        : a.state === 'sign-in' ? [
          $('p', {}, 'Sign in to Tailscale to finish. You can make a free account there if you don\'t have one.'),
          a.url ? $('a', { class: 'btn blue', style: 'align-self: flex-start; display: inline-flex; align-items: center; text-decoration: none', href: a.url, target: '_blank', rel: 'noopener' }, 'Sign in to Tailscale')
            : $('p', { class: 'muted', role: 'status' }, 'Waiting for the sign-in link.'),
          $('button', { class: 'btn link', style: 'align-self: flex-start', onclick: set('away-on') }, 'Get a new link'),
          turnOff('Cancel', 'away-off')]
          : a.state === 'installing' ? $('p', { class: 'muted', role: 'status' }, 'Setting up. This can take a few minutes.')
            : $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: set('away-on') }, 'Turn on away from home')));
  }
  return [
    $('div', {}, $('h1', {}, 'Devices'), $('p', { class: 'muted' }, 'Phones and computers connected to Kuraboshi, and how they get in.')), noticeBar(),
    $('div', { class: 'two' },
      $('div', { class: 'stack' }, cards,
        $('div', { class: 'card stack' }, $('h2', {}, owner ? 'Everyone\'s devices' : 'Your devices'),
          devices.length ? devices.map((d) => {
            let armed = false;
            const b = $('button', { class: 'btn link', style: 'color: var(--warn)', 'aria-label': 'Remove ' + d.name, onclick: async () => {
              if (!armed) { armed = true; b.textContent = 'Yes, remove it'; return; }
              try { await api('DELETE', '/api/devices/' + d.id); S.notice = { text: d.name + ' was removed. Its network drives stop working.' }; render(); } catch (ex) { fail(ex); }
            } }, 'Remove');
            return $('div', { class: 'row' }, $('span', { class: 'grow' }, $('b', {}, d.name), $('br'),
              $('span', { class: 'small muted' }, (d.mine ? 'Yours' : d.owner) + ', last used ' + when(d.seen))), b);
          }) : $('p', { class: 'muted' }, 'None yet.'))),
      !window.KuraAndroid && $('div', { class: 'stack' }, phoneCard(), androidCard(), APP ? $('p', { class: 'small muted' }, 'This app gets its new versions from this server. Older ones asked GitHub. If yours has trouble finding a new version, open ' + location.host + ' in a browser, choose Devices, and install the app from there over this one.') : computerCards(apps)))];
}

// ---------- Updates (real server only) ----------
async function updatesPage() {
  const u = await api('GET', '/api/updates');
  const act = (action, text) => async () => {
    try { await api('POST', '/api/updates', { action }); S.notice = text ? { text } : null; render(); } catch (ex) { fail(ex); }
  };
  // Kuraboshi restarts while a new version goes in, so wait for it to come back, then load the new page.
  const follow = (action) => async (e) => {
    e.target.disabled = true;
    try { await api('POST', '/api/updates', { action }); } catch (ex) { return fail(ex); }
    const words = $('p', { class: 'muted', role: 'status' }, 'Working. This page may lose the connection for a moment, and comes back by itself.');
    card.replaceChildren($('h2', {}, 'Installing'), words);
    const started = Date.now();
    const look = async () => {
      let now = null;
      try { const r = await fetch('/api/updates'); if (r.ok) now = await r.json(); } catch (ex) { /* restarting */ }
      if (now && !now.busy && now.at && now.at !== u.at) return location.reload();
      if (Date.now() - started > 8 * 60000) { words.textContent = 'This is taking longer than it should. Reload the page to see where it is.'; return null; }
      return setTimeout(look, 3000);
    };
    setTimeout(look, 4000);
    return null;
  };
  const auto = $('input', { type: 'checkbox', checked: u.auto, onchange: act(u.auto ? 'auto-off' : 'auto-on') });
  let armed = false;
  const back = u.previous && $('button', { class: 'btn', style: 'align-self: flex-start', onclick: (e) => {
    if (!armed) { armed = true; back.textContent = 'Yes, go back to ' + u.previous; return null; }
    return follow('back')(e);
  } }, 'Go back to ' + u.previous);
  const card = $('div', { class: 'card stack' },
    $('h2', {}, u.busy ? 'Installing ' + u.busy : u.new ? 'Version ' + u.new.version + ' is ready' : 'You have the newest version'),
    u.new && u.new.notes && $('p', { class: 'muted', style: 'white-space: pre-line' }, u.new.notes),
    u.new && !u.busy && $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: follow('now') }, 'Install it now'),
    $('p', { class: 'small muted' }, u.checked ? 'Last looked: ' + when(u.checked) : 'Has not looked for a new version yet.'),
    !u.busy && $('button', { class: 'btn', style: 'align-self: flex-start', onclick: act('check') }, 'Look for a new version'));
  return [
    $('div', {}, $('h1', {}, 'Updates'), $('p', { class: 'muted' }, 'Installed: Kuraboshi ' + u.installed)),
    noticeBar(),
    u.restart && $('p', { class: 'practice' }, 'Ubuntu installed a security update that takes effect after a restart. You can restart from Drives and heat when it suits you.'),
    $('div', { class: 'two' }, $('div', { class: 'stack' }, card,
      u.result && $('div', { class: 'card stack' }, $('h2', {}, 'Last time'), $('p', { class: 'muted' }, when(u.at) + ': ' + u.result))),
    $('div', { class: 'stack' },
      $('div', { class: 'card stack' }, $('h2', {}, 'Automatic updates'),
        $('label', { class: 'row', style: 'min-height: 44px; flex-wrap: nowrap' }, auto, $('span', {}, 'Install new versions at night, around 4:00')),
        $('p', { class: 'small muted' }, 'Kuraboshi is away for under a minute. It waits if files are being uploaded. If a new version doesn\'t start, the old one comes back by itself.')),
      keyCard(u),
      back && $('div', { class: 'card stack' }, $('h2', {}, 'Something wrong?'),
        $('p', { class: 'small muted' }, 'Your files and users stay as they are.'), back))),
  ];
}

// The key that lets this server, and nobody else, read new versions from GitHub
function keyCard(u) {
  const day = (d) => new Date(d + 'T12:00:00').toLocaleDateString([], { day: 'numeric', month: 'long', year: 'numeric' });
  const left = u.key_until ? (new Date(u.key_until + 'T12:00:00') - Date.now()) / 86400000 : null;
  const names = { windows: 'Windows', android: 'Android', linux: 'Linux', 'mac-arm64': 'Mac with M chip', 'mac-x64': 'Mac with Intel' };
  const apps = Object.entries(u.apps || {}).map(([k, v]) => names[k] + ' ' + v).join(', ');
  const box = $('input', { type: 'password', autocomplete: 'off', spellcheck: false, placeholder: 'github_pat_…', 'aria-label': 'Update key' });
  const save = async (e) => {
    e.preventDefault();
    const b = e.target.querySelector('button');
    b.disabled = true; b.textContent = 'Trying it';
    try { await api('POST', '/api/updates/key', { text: box.value }); const now = await api('GET', '/api/updates'); S.notice = { text: now.key_sure ? 'The key works. The server gets its updates and the newest apps with it from now on.' : 'The key is saved. Kuraboshi is still public on GitHub, where any key works. Once it is private, choose Look for a new version, to be sure that this is the right one.' }; render(); } catch (ex) { b.disabled = false; b.textContent = 'Save'; fail(ex); }
  };
  let armed = false;
  const off = $('button', { class: 'btn link', style: 'align-self: flex-start', onclick: async () => {
    if (!armed) { armed = true; off.textContent = 'Yes, remove the key'; return; }
    try { await api('POST', '/api/updates', { action: 'key-off' }); S.notice = null; render(); } catch (ex) { fail(ex); }
  } }, 'Remove the key');
  return $('div', { class: 'card stack' }, $('h2', {}, 'Update key'),
    u.key_error ? $('p', { class: 'error' }, u.key_error) : u.key ? $('p', { class: left != null && left < 30 ? 'practice' : 'muted' }, u.key_until ? (left < 0 ? 'The key ran out on ' : u.key_sure ? 'The key works until ' : 'A key is in place until ') + day(u.key_until) + '.' + (left < 30 ? ' Put in a new one, or the server and its apps get no new versions.' : '') : 'A key is in place.')
      : $('p', { class: 'muted' }, 'When Kuraboshi is private on GitHub, this server needs a key to get new versions, for itself and for the apps.'),
    $('p', { class: 'small muted' }, $('a', { href: 'https://github.com/settings/personal-access-tokens/new?name=Kuraboshi+server&contents=read&expires_in=365', target: '_blank', rel: 'noopener' }, 'Make a key on GitHub'),
      '. Under Repository access choose Only select repositories, then kuraboshi. Under Permissions it needs Contents, read-only, and nothing else. Copy it in here.'),
    $('form', { class: 'row', onsubmit: save }, box, $('button', { class: 'btn' }, 'Save')),
    u.key && off,
    $('p', { class: 'small muted' }, (apps ? 'Apps on this server: ' + apps + '.' : 'The apps aren\'t on this server yet.') + (u.apps_busy ? ' New ones are being fetched now.' : !apps && !u.apps_error ? ' They come by themselves, usually within an hour.' : '')),
    u.apps_error && !u.apps_busy && $('p', { class: 'small muted' }, 'Last time not all of them could be fetched: ' + u.apps_error));
}

// ---------- Users ----------
async function usersPage() {
  const me = S.state.me;
  const { users, drives } = await api('GET', '/api/users');
  const picked = users.find((u) => u.id === S.sel);
  const isNew = !picked;
  const locked = picked && (picked.level === 'owner' || (picked.level === 'admin' && me.level !== 'owner'));
  const form = { name: '', level: picked ? picked.level : 'member', access: Object.assign({}, picked ? picked.access : {}), away: picked ? picked.away : true };
  const pick = (id) => { S.sel = id; S.code = null; S.notice = null; render(); };
  const list = $('div', { class: 'stack', style: 'gap: 8px' },
    users.map((u) => $('button', { class: 'person', 'aria-pressed': String(u.id === S.sel), onclick: () => pick(u.id) },
      $('b', {}, u.name), $('br'),
      $('span', { class: 'small muted' }, LEVEL_WORDS[u.level] + (u.waiting ? ', has not set a password yet' : '')))),
    $('button', { class: 'person new', 'aria-pressed': String(isNew), onclick: () => pick('new') }, 'New user'));

  const panel = $('div', { class: 'card stack' });
  const draw = () => {
    const kids = [];
    if (S.code) {
      kids.push($('div', { class: 'note stack', role: 'status' },
        $('p', {}, 'Give ' + S.code.name + ' this one-time code. On the sign-in page they choose "I have a one-time code" and set their own password.'),
        $('div', { class: 'code' }, S.code.code),
        $('p', { class: 'small muted' }, 'It works once, for 7 days, and is only shown now.')));
    }
    if (locked) {
      kids.push($('h2', {}, picked.name), $('p', { class: 'muted' }, picked.level === 'owner'
        ? 'The owner can do everything, and nobody can change or remove them.'
        : 'Only the owner can change or remove admins.'));
      panel.replaceChildren(...kids);
      return;
    }
    const nameInput = $('input', { type: 'text', value: form.name, oninput: () => { form.name = nameInput.value; } });
    kids.push(isNew ? $('label', { class: 'field' }, $('span', {}, 'Name'), nameInput) : $('h2', {}, picked.name));
    const levels = [['admin', 'Admin', 'Runs the server with you'], ['member', 'Member', 'Uses the drives you pick'], ['guest', 'Guest', 'Can only view files']];
    kids.push($('div', { class: 'stack', style: 'gap: 8px' }, $('h2', {}, 'Permission level'),
      $('div', { class: 'tabs', role: 'group', 'aria-label': 'Permission level', style: 'align-self: flex-start' }, levels.map(([key, label]) =>
        $('button', { 'aria-pressed': String(form.level === key), disabled: key === 'admin' && me.level !== 'owner', onclick: () => { form.level = key; draw(); } }, label))),
      $('p', { class: 'small muted' }, levels.find((l) => l[0] === form.level)[2] + (me.level !== 'owner' ? '. Only the owner can make admins.' : '.'))));
    if (form.level === 'admin') {
      kids.push($('p', { class: 'muted' }, 'Admins can open and change every drive.'));
    } else {
      kids.push($('div', { class: 'stack', style: 'gap: 8px' }, $('h2', {}, 'Drives they can open'),
        drives.map((d) => {
          let mode = form.access[d.key] || 0;
          if (form.level === 'guest' && mode === 2) mode = form.access[d.key] = 1;
          return $('div', { class: 'row', style: 'background: var(--card2); border-radius: 14px; padding: 8px 12px' },
            $('div', { class: 'grow' }, $('b', {}, d.name), $('br'), $('span', { class: 'small muted' }, d.note)),
            $('div', { class: 'tabs', role: 'group', 'aria-label': 'Access to ' + d.name }, [[0, 'None'], [1, 'View'], [2, 'Edit']].map(([m, label]) =>
              $('button', { 'aria-pressed': String(mode === m), disabled: m === 2 && form.level === 'guest', onclick: () => { form.access[d.key] = m; draw(); } }, label))));
        })));
    }
    const away = $('input', { type: 'checkbox', checked: form.away, onchange: () => { form.away = away.checked; } });
    kids.push($('label', { class: 'row', style: 'min-height: 44px' }, away, 'Can connect away from home'));
    const body = () => ({ level: form.level, access: form.level === 'admin' ? {} : form.access, away: form.away });
    if (isNew) {
      kids.push($('div', { class: 'row' }, $('button', {
        class: 'btn main', onclick: async () => {
          try {
            const r = await api('POST', '/api/users', Object.assign({ name: form.name }, body()));
            S.sel = r.id; S.code = { name: form.name.trim(), code: r.code }; S.notice = null; render();
          } catch (ex) { fail(ex); }
        },
      }, 'Create user'), $('span', { class: 'small muted' }, 'They set their own password with a one-time code.')));
    } else {
      let armed = false;
      const remove = $('button', {
        class: 'btn danger', onclick: async () => {
          if (!armed) { armed = true; remove.textContent = 'Yes, remove ' + picked.name; return; }
          try { await api('DELETE', '/api/users/' + picked.id); S.sel = 'new'; S.code = null; S.notice = { text: picked.name + ' was removed. Their files stay where they are.' }; render(); }
          catch (ex) { fail(ex); }
        },
      }, 'Remove user');
      kids.push($('div', { class: 'row' },
        $('button', { class: 'btn main', onclick: async () => { try { await api('PUT', '/api/users/' + picked.id, body()); S.notice = { text: 'Saved.' }; render(); } catch (ex) { fail(ex); } } }, 'Save changes'),
        $('button', { class: 'btn', title: 'Signs them out everywhere and lets them set a new password', onclick: async () => { try { const r = await api('POST', '/api/users/' + picked.id + '/code'); S.code = { name: picked.name, code: r.code }; render(); } catch (ex) { fail(ex); } } }, 'New one-time code'),
        remove));
    }
    panel.replaceChildren(...kids);
  };
  draw();
  return [$('h1', {}, 'Users'), noticeBar(),
    $('div', { class: 'two people' }, list, panel)];
}

// ---------- Permission levels ----------
async function levelsPage() {
  let { rows } = await api('GET', '/api/levels');
  const cols = ['owner', 'admin', 'member', 'guest'];
  const wrap = $('div', { class: 'card scroll' });
  const draw = () => {
    wrap.replaceChildren($('table', {},
      $('thead', {}, $('tr', {}, $('th', {}, 'Can they…'), cols.map((c) => $('th', { class: 'c', scope: 'col' }, LEVEL_WORDS[c])))),
      $('tbody', {}, rows.map((r) => $('tr', {},
        $('th', { scope: 'row', style: 'font-size: 15px; color: var(--ink); padding: 12px 10px; border-top: 1px solid var(--line)' }, r.label, !r.built && $('span', { class: 'tag' }, 'not built yet')),
        cols.map((c) => {
          const cell = r.cells[c];
          if ('fixed' in cell) return $('td', { class: 'c' }, $('span', { class: cell.fixed ? 'yes' : 'no', 'aria-label': cell.fixed ? 'Always allowed' : 'Never allowed' }, cell.fixed ? '✓' : '–'));
          const box = $('input', {
            type: 'checkbox', checked: cell.on, 'aria-label': r.label + ', ' + LEVEL_WORDS[c],
            onchange: async () => { try { rows = (await api('PUT', '/api/levels', { perm: r.key, level: c, on: box.checked })).rows; draw(); } catch (ex) { fail(ex); } },
          });
          return $('td', { class: 'c' }, $('label', { style: 'display: inline-grid; place-items: center; width: 44px; height: 44px' }, box));
        }))))));
  };
  draw();
  return [
    $('div', { class: 'row' }, $('div', { class: 'grow' }, $('h1', {}, 'Permission levels'), $('p', { class: 'muted' }, 'A tick box changes that level for everyone who has it.')),
      $('button', { class: 'btn', onclick: async () => { try { rows = (await api('POST', '/api/levels/reset')).rows; draw(); } catch (ex) { fail(ex); } } }, 'Back to defaults')),
    noticeBar(), wrap,
    $('p', { class: 'small muted' }, '✓ always allowed. – never allowed. Only the owner can change this page, and nobody can remove the owner.'),
  ];
}

// The pages are in files of their own that load after this one, so start when all of them are here.
document.addEventListener('DOMContentLoaded', () => boot().catch(() => { root.replaceChildren($('p', { class: 'error', style: 'margin: 24px' }, 'Kuraboshi could not be reached. Is it still running?')); }));
