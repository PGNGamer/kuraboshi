// Kuraboshi on a phone: the same page with its own layout. Used in the Android app,
// from an iPhone's Home Screen, and in any narrow window.
'use strict';

const PHONE = window.matchMedia('(max-width: 800px)');
const DROID = window.KuraAndroid;                       // the Android app, when we are inside it
const IPHONE = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
const ON_HOME = navigator.standalone === true || window.matchMedia('(display-mode: standalone)').matches;
const TABS = [['home', 'Home'], ['files', 'Files'], ['backup', 'Backup'], ['more', 'More']];
const onPhone = () => PHONE.matches && !isHosting();
const droid = () => JSON.parse(DROID.state());
const canPush = () => window.isSecureContext && 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window;
const fileUrl = (drive, path) => '/api/files/download?' + q(drive, path);
const folderUrl = (drive, path) => '/api/files/download-folder?' + q(drive, path);
const viewUrl = (drive, path) => '/api/files/view?' + q(drive, path);
const KINDS = { image: /\.(jpe?g|png|gif|webp|heic)$/i, video: /\.(mp4|m4v|mov|webm)$/i, audio: /\.(mp3|m4a|flac|wav|ogg)$/i };
const mediaKind = (name) => Object.keys(KINDS).find((k) => KINDS[k].test(name));

PHONE.addEventListener('change', () => { if (S.state && S.state.me) { closeViewer(); render(); } });
if (window.isSecureContext && 'serviceWorker' in navigator && !DROID) navigator.serviceWorker.register('/sw.js').catch(() => {});

function phoneFrame(main, page) {
  const tab = TABS.some((t) => t[0] === page) ? page : 'more';
  return $('div', { class: 'phone' }, main,
    $('nav', { class: 'tabbar', 'aria-label': 'Main' }, TABS.map(([key, label]) =>
      $('button', { 'aria-current': key === tab ? 'page' : null, onclick: () => { if (key === 'files') { S.drive = null; S.path = ''; } go(key); window.scrollTo(0, 0); } }, label))));
}

// The Android back button. Answers whether there was something to go back from.
window.kuraBack = () => {
  if (Viewer.box) { closeViewer(); return true; }
  if (S.page === 'files' && S.drive) {
    if (S.path) S.path = S.path.split('/').slice(0, -1).join('/'); else S.drive = null;
    S.notice = null; render(); return true;
  }
  if (S.state && S.state.me && S.page && S.page !== 'home') { go(TABS.some((t) => t[0] === S.page) ? 'home' : 'more'); return true; }
  return false;
};

const GLYPH = {
  up: 'M12 19V5M5 12l7-7 7 7', bin: ICON_BIN(), plus: 'M12 5v14M5 12h14', lock: 'M7 11V8a5 5 0 0 1 10 0v3M5 11h14v9H5z',
  image: 'M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15 9h.01', video: 'M4 5h16v14H4zM10 9l5 3-5 3z', audio: 'M9 18V6l10-2v12M9 18a3 3 0 1 1-3-3 3 3 0 0 1 3 3zM19 16a3 3 0 1 1-3-3 3 3 0 0 1 3 3z', file: 'M6 3h8l4 4v14H6zM14 3v4h4',
};
function ICON_BIN() { return 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6'; }
const tileRow = (icon, title, text, onclick) => $(onclick ? 'button' : 'div', { class: 'tilerow', onclick },
  $('span', { class: 'glyph' }, svg(icon)), $('span', { class: 'grow' }, $('b', {}, title), text && $('span', { class: 'small muted' }, text)));

// ---------- Home ----------
async function homePage() {
  const me = S.state.me, st = S.state.storage;
  const [h, { drives }, photos, bin] = await Promise.all([
    me.perms.health ? api('GET', '/api/health').catch(() => null) : null, api('GET', '/api/drives'), api('GET', '/api/photos').catch(() => null), api('GET', '/api/trash').catch(() => null)]);
  const hot = h && (h.stage === 'hot' || h.stage === 'warm');
  const ill = h && h.pool.health && h.pool.health !== 'ONLINE';
  const outside = /^100\.|\.ts\.net$/.test(location.hostname);
  const full = [...drives].sort((a, b) => b.used - a.used).filter((d) => d.used).slice(0, 3);
  return [
    $('div', {}, $('h1', {}, !st ? 'Storage is not available' : ill ? 'The storage has a problem' : hot ? 'Drives are getting warm' : 'All good'),
      $('p', { class: 'where' }, svg(GLYPH.lock), outside ? 'Private connection through Tailscale' : 'At home, on your own network')),
    noticeBar(),
    st && $('div', { class: 'space' },
      $('div', { class: 'row' }, $('b', { class: 'grow' }, size(st.total - st.used)), $('span', {}, 'free of ' + size(st.total))),
      $('div', { class: 'meter' }, full.map((d, i) => $('i', { style: `width:${Math.max(1, 100 * d.used / st.total)}%;background:${['#0F1A2A', '#33507A', '#57799F'][i]}` }))),
      full.length > 0 && $('div', { class: 'row small' }, full.map((d) => $('span', {}, d.name + ' ' + size(d.used))))),
    h && h.disks.length > 0 && $('button', { class: 'card heat', onclick: () => go('health') },
      $('span', { class: 'row' }, $('b', { class: 'grow' }, 'Drive heat'), $('span', { class: 'small muted' }, 'Limit ' + h.limit + '°')),
      $('span', { class: 'temps' }, h.disks.map((d) => $('span', { class: 'temp ' + d.state }, $('b', {}, d.temp == null ? '–' : d.temp + '°'),
        $('span', { class: 'bar' }, $('i', { style: 'width:' + (d.temp == null ? 0 : Math.min(100, 100 * d.temp / d.limit)) + '%' })), $('span', { class: 'small muted' }, d.name))))),
    photos && photos.may && tileRow(GLYPH.up, photos.count ? 'Photos on your server' : 'Back up your photos',
      photos.count ? photos.count.toLocaleString() + ', last one ' + when(photos.last) : 'None from you yet', () => go('backup')),
    canUpdate() && JSON.parse(DROID.update()).next && tileRow(GLYPH.up, 'New app version', 'Version ' + JSON.parse(DROID.update()).next + ' is ready to install', () => go('more')),
    bin && tileRow(GLYPH.bin, 'Trash bin', bin.items.length ? bin.items.length + (bin.items.length === 1 ? ' file' : ' files') + ' you can get back' : 'Empty', () => go('trash')),
  ];
}

// ---------- Backup ----------
const sw = (name, what, on, flip) => $('button', { class: 'switch', role: 'switch', 'aria-checked': String(on), onclick: flip },
  $('span', { class: 'grow' }, $('b', {}, name), $('span', { class: 'small muted' }, what)), $('span', { class: 'knob' }));

function mosaic(photos) {
  return photos.latest.length > 0 && $('div', { class: 'mosaic n' + photos.latest.length }, photos.latest.map((path) =>
    $('img', { src: viewUrl('photos', path), alt: '', loading: 'lazy', onerror: (e) => e.target.remove() })));
}

async function backupPage() {
  const photos = await api('GET', '/api/photos');
  if (!photos.may) return [$('h1', {}, 'Backup'), $('p', { class: 'muted' }, 'You need "view and edit" on the Photos drive to back up photos. Ask the owner.')];
  const have = photos.count ? photos.count.toLocaleString() + (photos.count === 1 ? ' photo or video is' : ' photos and videos are') + ' on your server' : 'Nothing from you on the server yet';
  if (DROID) return droidBackup(photos, have);
  const pick = $('input', { type: 'file', multiple: true, hidden: true, accept: 'image/*,video/*', onchange: async () => {
    const files = [...pick.files];
    pick.value = '';
    if (files.length) try { await backUp(files); } catch (ex) { fail(ex); }
  } });
  return [
    $('div', {}, $('h1', {}, 'Backup'), $('p', { class: 'muted' }, have)), noticeBar(), mosaic(photos),
    $('button', { class: 'btn main tall', onclick: () => pick.click() }, 'Pick photos to back up'), pick,
    $('p', { class: 'small muted' }, IPHONE
      ? 'Pick as many as you like, even all of them again: what is already on your server is skipped. Keep Kuraboshi open until it is done. Apple only lets apps from its store do this by themselves.'
      : 'What is already on your server is skipped.'),
  ];
}

async function backUp(files) {
  const label = S.state.me.name + (IPHONE ? '\'s iPhone' : '\'s phone');
  let skipped = 0;
  const jobs = [];
  for (let i = 0; i < files.length; i += 400) {
    const some = files.slice(i, i + 400);
    const { paths } = await api('POST', '/api/photos/plan', { phone: label, items: some.map((f) => ({ name: f.name, size: f.size, taken: f.lastModified / 1000 })) });
    some.forEach((file, n) => {
      if (paths[n] === null) { skipped++; return; }
      jobs.push({ file, drive: 'photos', folder: '', path: paths[n], done: () => api('POST', '/api/photos/done', { name: file.name, size: file.size, taken: file.lastModified / 1000, path: paths[n] }) });
    });
  }
  if (!jobs.length) { S.notice = { text: 'All of these are already on your server.' }; return render(); }
  S.notice = skipped ? { text: skipped + ' of them are already on your server and are skipped.' } : null;
  render();
  Up.queue.push(...jobs);
  if (!Up.busy) runUploads();
}

const DROID_WORDS = {
  idle: 'Backed up', working: 'Backing up', off: 'Backup is off', permission: 'Photos aren\'t allowed yet', wifi: 'Waiting for Wi-Fi', charge: 'Waiting for the charger',
  hot: 'Waiting for the drives to cool', offline: 'Your server isn\'t reachable', refused: 'The server said no', waiting: 'New photos are waiting',
};
function droidBackup(photos, have) {
  const box = $('div', { class: 'stack' });
  let was = null;
  const draw = () => {
    if (!box.isConnected && box.childNodes.length) return;
    const d = droid();
    // Count again when it is done. When the server can't be reached, what is on the screen stays.
    if (was === 'working' && d.status !== 'working') api('GET', '/api/photos').then(() => { if (box.isConnected) render(); }).catch(() => {});
    was = d.status;
    const flip = (key) => () => { DROID.set(key, !d[key]); draw(); };
    const text = d.status === 'working' ? (d.name ? d.name + ' ' : '') + (d.total ? '(' + (d.done + 1) + ' of ' + d.total + ')' : '') : d.status === 'refused' ? d.error : have + (d.left ? ', ' + d.left + ' still to go' : '');
    box.replaceChildren(...[
      $('div', {}, $('h1', {}, DROID_WORDS[d.status] || 'Backup'), $('p', { class: 'muted', role: 'status' }, text)),
      d.status === 'working' && $('div', { class: 'bar' }, $('i', { style: 'width:' + d.percent + '%' })),
      mosaicBox,
      $('div', { class: 'card switches' },
        sw('Photos and videos', 'Back up new ones automatically', d.auto, flip('auto')),
        sw('Use mobile data', 'Off waits for Wi-Fi', d.data, flip('data')),
        sw('Only while charging', 'Saves your battery', d.charge, flip('charge')),
        sw('Pause when drives run warm', 'Goes on by itself when they have cooled', d.heat, flip('heat'))),
      d.status === 'permission' ? $('button', { class: 'btn main tall', onclick: () => DROID.askPhotos() }, 'Allow photos and videos')
        : $('button', { class: 'btn main tall', onclick: () => { if (d.status === 'working') DROID.stop(); else DROID.run(); draw(); } }, d.status === 'working' ? 'Stop' : 'Back up now'),
      d.some && $('p', { class: 'small muted' }, 'Android only shares the photos you picked with Kuraboshi. To back up all of them, choose "Allow all" for photos in the phone\'s settings for this app.'),
    ].filter(Boolean));
  };
  const mosaicBox = mosaic(photos) || $('span', { hidden: true });
  window.kuraChanged = draw;
  draw();
  return [box];
}

// ---------- More ----------
async function morePage() {
  const me = S.state.me;
  const rest = PAGES.filter((p) => p[1] && p[2](me.perms, me) && !TABS.some((t) => t[0] === p[0]));
  return [
    $('h1', {}, 'More'), noticeBar(),
    IPHONE && !ON_HOME && phoneCard(),
    /Android/.test(navigator.userAgent) && !DROID && androidCard(),
    me.perms.health && await alertCard(),
    $('div', { class: 'card links' }, rest.map((p) => $('button', { onclick: () => go(p[0]) }, p[1]))),
    $('div', { class: 'row' }, $('span', { class: 'muted grow' }, me.name + ', ' + LEVEL_WORDS[me.level].toLowerCase()),
      DROID ? leave() : $('button', { class: 'btn link', onclick: async () => { await stopPush(); await api('POST', '/api/logout'); boot(); } }, 'Sign out')),
    DROID && updateCard(),
  ];
}
// ---------- new versions of the Android app ----------
const canUpdate = () => DROID && typeof DROID.update === 'function';      // up to 1.0.1 the app couldn't
function updateCard() {
  if (!canUpdate()) {
    return $('div', { class: 'card stack' }, $('h2', {}, 'App version ' + droid().version),
      $('p', { class: 'small muted' }, 'Newer versions of this app update by themselves. Install the next one by hand once more: open ' + location.host + ' in this phone\'s browser, choose More, tap Download, and install it over this one.'));
  }
  const box = $('div', { class: 'card stack' });
  const draw = () => {
    if (!box.isConnected && box.childNodes.length) return;
    const u = JSON.parse(DROID.update()), wait = ['looking', 'loading'].includes(u.state);
    const text = { idle: u.looked ? 'Last looked: ' + when(u.looked) : 'Has not looked for a new version yet.', looking: 'Looking for a new version…', newest: 'You have the newest version.',
      found: 'Version ' + u.next + ' is here.', loading: 'Getting version ' + u.next + '…', asking: 'Android may ask you to allow it. The app closes while version ' + u.next + ' is put in, then you can open it again.', failed: u.error }[u.state];
    const offer = u.next && (u.state === 'found' || u.state === 'asking' || u.state === 'failed');
    box.replaceChildren(...[
      $('h2', {}, 'App version ' + u.version),
      $('p', { class: u.state === 'failed' ? 'error' : 'muted', role: 'status' }, text),
      u.state === 'failed' && /^1\.(1\.\d+|2\.0)$/.test(u.version) && $('p', { class: 'small muted' }, 'This version still looks at GitHub, and newer ones ask your server. Install the next one by hand once: open ' + location.host + ' in this phone\'s browser, choose More, tap Download, and install it over this one.'),
      $('button', { class: 'btn' + (offer ? ' main' : ''), style: 'align-self: flex-start', disabled: wait, onclick: () => { if (offer) DROID.updateNow(); else DROID.updateLook(); } }, offer ? 'Install ' + u.next : 'Look for a new version'),
      $('div', {}, sw('Update by itself', 'On Wi-Fi, while you aren\'t using the app', u.auto, () => { DROID.set('updates', !u.auto); draw(); })),
    ].filter(Boolean));
  };
  window.kuraUpdated = draw;
  draw();
  return box;
}

function leave() {
  let armed = false;
  const b = $('button', { class: 'btn link', onclick: () => { if (armed) DROID.leave(); else { armed = true; b.textContent = 'Yes, disconnect it'; } } }, 'Disconnect this phone');
  return b;
}

async function alertCard() {
  const what = 'When a drive gets warm or the storage has a problem';
  if (DROID) {
    const d = droid();
    return $('div', { class: 'card switches' }, sw('Alerts', what + '. Looked up about every 15 minutes.', d.alerts, () => { DROID.set('alerts', !d.alerts); setTimeout(render, 300); }));
  }
  if (!canPush()) return null;
  const reg = await navigator.serviceWorker.getRegistration();
  const sub = reg && Notification.permission === 'granted' ? await reg.pushManager.getSubscription() : null;
  const card = $('div', { class: 'card switches' }, sw('Alerts', what, !!sub, async () => {
    try {
      if (sub) { await stopPush(); return render(); }
      // Asked first of all, since phones only allow the question right after a tap.
      if (await Notification.requestPermission() !== 'granted') throw new Error('Alerts are not allowed for Kuraboshi. You can change that in the phone\'s settings, under Notifications.');
      const { key } = await api('GET', '/api/push');
      const raw = Uint8Array.from(atob(key.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
      const ready = await navigator.serviceWorker.ready;
      const fresh = await ready.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: raw });
      await api('POST', '/api/push', { text: fresh.endpoint });
      await api('POST', '/api/push/test');
      S.notice = { text: 'Alerts are on. A test should arrive in a moment.' };
      render();
    } catch (ex) { fail(ex); }
  }));
  return card;
}
async function stopPush() {
  if (!canPush()) return;
  const reg = await navigator.serviceWorker.getRegistration();
  const sub = reg && await reg.pushManager.getSubscription();
  if (sub) { await api('POST', '/api/push/remove', { text: sub.endpoint }).catch(() => {}); await sub.unsubscribe(); }
}

// ---------- putting it on a phone ----------
const ANDROID_APP = '/api/apps/Kuraboshi-Android.apk';
function phoneCard() {
  const steps = $('div', { class: 'stack' }, $('p', { class: 'muted' }, 'Looking…'));
  const owner = S.state.me.level === 'owner';
  const out = (href, text) => $('a', { href, target: '_blank', rel: 'noopener' }, text);
  const again = (label) => owner && $('button', { class: 'btn', style: 'align-self: flex-start', onclick: async (e) => {
    e.target.disabled = true; e.target.textContent = 'Checking. This can take a minute.';
    try { show(await api('POST', '/api/phone')); } catch (ex) { steps.replaceChildren($('p', { class: 'error', role: 'alert' }, ex.message), again('Try again')); }
  } }, label);
  const show = (p) => {
    const list = p.state === 'ready' ? [
      $('ol', { class: 'steps' },
        $('li', {}, 'Install ', out('https://apps.apple.com/app/tailscale/id1470499037', 'Tailscale'), ' on the iPhone, sign in with the same account, and turn it on.'),
        $('li', {}, 'In Safari on the iPhone, open ', $('a', { href: 'https://' + p.name + '/', style: 'overflow-wrap: anywhere' }, p.name), ' and sign in.'),
        $('li', {}, 'Tap the Share button, then Add to Home Screen.'),
        $('li', {}, 'Open Kuraboshi from the Home Screen, sign in once more, and turn on Alerts under More.')),
    ] : p.state === 'https-off' ? [
      $('p', {}, 'One switch is missing at Tailscale. Open its ', out('https://login.tailscale.com/admin/dns', 'DNS page'), ', scroll to HTTPS Certificates and choose Enable HTTPS.'),
      $('p', { class: 'small muted' }, 'The server\'s Tailscale name, ' + p.name + ', then appears in a public list of certificates. Nobody can reach the server through it.'),
      again('I did that, check again'),
    ] : p.state === 'failed' ? [$('p', { class: 'error' }, 'The certificate didn\'t work: ' + p.error), again('Try again')] : [
      $('p', {}, 'First turn on "Away from home"' + (owner ? ' on the Devices page' : '. Only the owner can do that') + '. iPhones only run Home Screen apps from an address they trust, and Tailscale gives your server one for free.'), again('Check again')];
    steps.replaceChildren(...list.filter(Boolean));
  };
  api('GET', '/api/phone').then(show).catch((ex) => steps.replaceChildren($('p', { class: 'error' }, ex.message)));
  return $('div', { class: 'card stack' }, $('h2', {}, 'iPhone app'), $('p', { class: 'small muted' }, 'Free, without the App Store. Files, photos and alerts, at home and away.'), steps);
}
function androidCard() {
  const spot = $('div', {});
  const card = $('div', { class: 'card stack', hidden: true }, $('h2', {}, 'Android app'),
  $('p', { class: 'small muted' }, 'For Android 10 and newer. Backs up photos by itself. Open this page on the phone, tap Download, open the file and allow installing it.'),
  spot,
  $('p', { class: 'small muted' }, 'Connect it for the first time at home. It works away from home with the Tailscale app on the phone.'));
  api('GET', '/api/phone').then((p) => {
    card.hidden = !p.android;
    spot.replaceChildren(p.android_here ? $('a', { download: '', class: 'btn', style: 'display: inline-flex; align-items: center; text-decoration: none', href: ANDROID_APP }, 'Download') : $('p', { class: 'muted' }, LATER));
  }).catch(() => {});
  return card;
}

// ---------- files on a phone ----------
function phoneFiles(entries, canEdit, open, del) {
  if (!entries.length) return $('p', { class: 'muted' }, 'Nothing here yet.' + (canEdit ? ' Use Upload to add files.' : ''));
  return $('div', { class: 'filelist' }, entries.map((e) => $('button', { onclick: () => (e.dir ? open(join(S.path, e.name)) : view(entries, e, canEdit, del)) },
    $('span', { class: 'glyph' + (e.dir ? ' dir' : '') }, svg(e.dir ? ICON.folder : GLYPH[mediaKind(e.name) || 'file'])),
    $('span', { class: 'grow' }, $('b', {}, e.name), $('span', { class: 'small muted' }, (e.dir ? 'Folder' : size(e.size)) + ', ' + when(e.changed))))));
}

const Viewer = { box: null };
function closeViewer() { if (Viewer.box) { Viewer.box.remove(); Viewer.box = null; document.body.style.overflow = ''; } }

function view(entries, start, canEdit, del) {
  closeViewer();
  const files = entries.filter((e) => !e.dir), drive = S.drive.key, folder = S.path;
  let at = files.indexOf(start);
  const name = $('b', { class: 'grow' }), stage = $('div', { class: 'stage' }), foot = $('div', { class: 'row vfoot' });
  const box = $('div', { class: 'viewer', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'File' },
    $('div', { class: 'row vhead' }, name, $('button', { class: 'btn', onclick: closeViewer }, 'Close')), stage, foot);
  const show = () => {
    const e = files[at], path = join(folder, e.name), kind = mediaKind(e.name), src = viewUrl(drive, path);
    name.textContent = e.name;
    const cant = (why) => $('div', { class: 'cant' }, $('span', { class: 'glyph' }, svg(GLYPH[kind || 'file'])), $('p', {}, why), $('p', { class: 'small muted' }, size(e.size)));
    const failed = () => stage.replaceChildren(cant('This phone can\'t show this kind of file. Save it to open it in another app.'));
    stage.replaceChildren(kind === 'image' ? $('img', { src, alt: e.name, onerror: failed })
      : kind === 'video' ? $('video', { src, controls: true, playsInline: true, onerror: failed })
        : kind === 'audio' ? $('audio', { src, controls: true, onerror: failed }) : cant('Save it to open it in another app.'));
    let armed = false;
    const bin = canEdit && $('button', { class: 'btn', onclick: () => { if (!armed) { armed = true; bin.textContent = 'Move to trash bin'; } else { closeViewer(); del(e); } } }, 'Delete');
    foot.replaceChildren(...[files.length > 1 && $('button', { class: 'btn', 'aria-label': 'Previous file', disabled: at === 0, onclick: () => step(-1) }, '‹'),
      saver(drive, path, e), bin, files.length > 1 && $('button', { class: 'btn', 'aria-label': 'Next file', disabled: at === files.length - 1, onclick: () => step(1) }, '›')].filter(Boolean));
  };
  const step = (by) => { if (files[at + by]) { at += by; show(); } };
  let x0 = null;
  stage.addEventListener('touchstart', (e) => { x0 = e.touches.length === 1 ? e.touches[0].clientX : null; }, { passive: true });
  stage.addEventListener('touchend', (e) => { const d = x0 === null ? 0 : e.changedTouches[0].clientX - x0; if (Math.abs(d) > 70 && !e.target.closest('video, audio')) step(d < 0 ? 1 : -1); });
  box.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeViewer(); });
  Viewer.box = box;
  document.body.append(box);
  document.body.style.overflow = 'hidden';
  show();
  box.querySelector('.vhead .btn').focus();
}

// On an iPhone's Home Screen a download has nowhere to go, so the file is handed to the
// phone's own Share sheet, which can put it in Photos or Files.
function saver(drive, path, e) {
  const href = fileUrl(drive, path);
  if (DROID) return $('button', { class: 'btn main', onclick: () => DROID.save(drive, path) }, 'Save');
  if (!(IPHONE && ON_HOME && navigator.canShare && e.size < 400e6)) return $('a', { class: 'btn main alink', href, download: e.name }, 'Save');
  let ready = null;
  const b = $('button', { class: 'btn main', onclick: async () => {
    try {
      if (!ready) {
        b.disabled = true; b.textContent = 'Getting it…';
        const res = await fetch(href);
        if (!res.ok) throw new Error('That didn\'t work. Try again.');
        const blob = await res.blob();
        const type = { heic: 'image/heic', jpg: 'image/jpeg', jpeg: 'image/jpeg', png: 'image/png', gif: 'image/gif', mp4: 'video/mp4', mov: 'video/quicktime', pdf: 'application/pdf', txt: 'text/plain' }[e.name.split('.').pop().toLowerCase()] || 'application/octet-stream';
        ready = new File([blob], e.name, { type });
        b.disabled = false;
      }
      await navigator.share({ files: [ready] });
      b.textContent = 'Save';
    } catch (ex) {
      b.disabled = false;
      // After a long wait the phone wants a fresh tap before it opens the sheet.
      b.textContent = ready ? (ex.name === 'AbortError' ? 'Save' : 'Ready, tap to save') : 'Try again';
    }
  } }, 'Save');
  return b;
}

// The small button in the list on a wide screen. A tablet can show that list inside the apps too.
function rowSaver(drive, path, e) {
  const look = { class: 'icon-btn', 'aria-label': 'Download ' + e.name, title: e.dir ? 'Download as a zip file' : 'Download' };
  const how = DROID && (e.dir ? 'saveFolder' : 'save');
  if (how) return typeof DROID[how] === 'function' && $('button', { ...look, onclick: () => DROID[how](drive, path) }, svg(ICON.down));
  if (e.dir && IPHONE && ON_HOME) return null;          // open the folder: the button there hands it over
  return $('a', { ...look, href: (e.dir ? folderUrl : fileUrl)(drive, path) }, svg(ICON.down));
}

// A whole folder, as a zip file. Nobody knows how big it gets, so an iPhone's Home Screen
// app, which has to hold all of it at once, stops at the same limit as for one file.
function folderSaver(drive, path) {
  const href = folderUrl(drive, path), name = path.split('/').pop() + '.zip', label = onPhone() ? 'Download' : 'Download folder';
  if (DROID) return typeof DROID.saveFolder === 'function' && $('button', { class: 'btn', onclick: () => DROID.saveFolder(drive, path) }, label);
  if (!(IPHONE && ON_HOME && navigator.canShare)) return $('a', { class: 'btn alink', style: 'color: inherit', href, download: name }, label);
  let ready = null;
  const b = $('button', { class: 'btn', onclick: async () => {
    try {
      if (!ready) {
        b.disabled = true; b.textContent = 'Getting it…';
        const res = await fetch(href);
        if (!res.ok) throw new Error('no');
        const from = res.body.getReader(), parts = [];
        for (let got = 0; ;) {
          const { done, value } = await from.read();
          if (done) break;
          parts.push(value); got += value.length;
          if (got > 400e6) {
            from.cancel(); b.textContent = label;
            S.notice = { text: 'That folder is too big for this app. Open Kuraboshi in Safari to download it.' };
            render(); return;
          }
        }
        ready = new File(parts, name, { type: 'application/zip' });
        b.disabled = false;
      }
      if (!navigator.canShare({ files: [ready] })) { ready = null; b.textContent = 'Use Safari for this'; return; }
      await navigator.share({ files: [ready] });
      b.textContent = label;
    } catch (ex) {
      b.disabled = false;
      b.textContent = ready ? (ex.name === 'AbortError' ? label : 'Ready, tap to save') : 'Try again';
    }
  } }, label);
  return b;
}
