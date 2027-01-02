// Websites, for the owner only. Uses the helpers from app.js, hosting.js and minecraft.js.
'use strict';

const SITE_KIND = { files: 'Simple website', wordpress: 'WordPress', app: 'Your own app', cloud: 'Kuraboshi Cloud' };
const SITE_TINT = { files: '#1F6F78', wordpress: '#2B5C8A', app: '#6A4A8C' };
const siteTile = (kind) => (kind === 'cloud' ? cloudTile() : tile(SITE_KIND[kind], SITE_TINT[kind]));
const left = (b) => { b.style.alignSelf = 'flex-start'; return b; };
const siteHome = (v) => 'http://' + (location.hostname.includes(':') ? '[' + location.hostname.replace(/[[\]]/g, '') + ']' : location.hostname) + ':' + v.port + '/';
const siteAt = (v) => (v.host ? 'https://' + v.host + '/' : siteHome(v));
const siteLink = (url) => $('a', { href: url, target: '_blank', rel: 'noopener', style: 'overflow-wrap: anywhere' }, url.replace(/^https?:\/\//, '').replace(/\/$/, ''));
const siteState = (v) => $('span', { class: 'pill' + (v.state === 'running' ? ' on' : '') + (v.state === 'failed' ? ' bad' : '') },
  { running: v.host ? 'Public' : 'Running', starting: 'Starting', stopping: 'Stopping', busy: v.doing === 'move' ? 'Moving its files' : v.doing === 'back' ? 'Going back' : 'Making a backup', failed: 'Stopped by a problem', stopped: v.empty ? 'Empty' : 'Stopped' }[v.state]);
const siteDo = (id, action, text) => act(() => api('POST', '/api/sites/' + id + '/power', { action }), text);
const siteUp = (v) => ['running', 'starting', 'busy', 'stopping'].includes(v.state);
const siteButtons = (v) => [
  siteUp(v) ? twoStep('Stop', 'Yes, stop it', () => siteDo(v.id, 'stop', v.name + ' is off.'), 'btn')
    : $('button', { class: 'btn blue', disabled: v.empty, onclick: () => siteDo(v.id, 'start', v.name + ' is starting.') }, 'Start'),
  siteUp(v) && $('button', { class: 'btn', onclick: () => siteDo(v.id, 'restart', v.name + ' is starting again.') }, 'Restart')];
function siteOpen(id, tab) { S.site = id; S.sitetab = tab || null; go('site'); }

async function siteList() {
  const { state, error, sites, cloudflare } = await api('GET', '/api/sites');
  const words = 'Only you see this page. People only see the websites you publish.';
  if (state === 'no-storage') return [words, [$('p', { class: 'error', role: 'alert' }, 'The storage isn\'t available, so websites can\'t be used.')]];
  if (state !== 'on') {
    if (state === 'installing') S.timer = setInterval(async () => { try { if ((await api('GET', '/api/sites')).state !== 'installing') render(); } catch (e) { /* next time */ } }, 4000);
    return [words, [$('div', { class: 'card stack', style: 'max-width: 680px' }, $('h2', {}, 'Websites'),
      $('p', {}, 'Run websites on this server: pages you made, WordPress, your own apps, or Kuraboshi Cloud. Each one starts private, and you choose which to publish.'),
      $('p', { class: 'small muted' }, 'Every website is shut in. It can\'t see your drives, this server or your home network, even if someone breaks into it.'),
      state === 'failed' && $('p', { class: 'error', role: 'alert' }, 'It didn\'t work: ' + error),
      state === 'installing' ? $('p', { class: 'muted', role: 'status' }, 'Setting up. This takes a few minutes.')
        : $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: () => act(() => api('POST', '/api/remote', { action: 'sites-on' })) }, 'Turn on websites'))]];
  }
  if (sites.some((v) => ['starting', 'stopping', 'busy'].includes(v.state))) S.timer = setInterval(async () => {
    try { const now = (await api('GET', '/api/sites')).sites; if (now.some((v, i) => !sites[i] || v.state !== sites[i].state)) render(); } catch (e) { /* next time */ }
  }, 4000);
  return [words, [
    sites.length ? $('div', { class: 'servers' }, sites.map((v) => $('div', { class: 'card stack' },
      $('div', { class: 'row', style: 'flex-wrap: nowrap' }, siteTile(v.kind), $('div', { class: 'grow' },
        $('button', { class: 'namelink', style: 'padding: 0; font: 600 18px var(--display)', onclick: () => siteOpen(v.id) }, v.name), $('div', { class: 'small muted' }, SITE_KIND[v.kind])), siteState(v)),
      $('div', { class: 'addr', style: 'min-height: 40px; align-items: center' }, v.empty ? 'Upload its files to start' : siteLink(siteAt(v))),
      $('div', { class: 'row' }, siteButtons(v), $('button', { class: 'btn', style: 'margin-left: auto', onclick: () => siteOpen(v.id) }, 'Open')))))
      : $('div', { class: 'card stack' }, $('h2', {}, 'No websites yet'), $('p', { class: 'muted' }, 'Make one with New server.')),
    cfCard(cloudflare)]];
}

// ---------- Cloudflare ----------
function cfCard(now) {
  if (now) {
    const live = $('p', { class: 'small muted', role: 'status' }, 'Asking Cloudflare.');
    api('GET', '/api/sites/cloudflare').then(({ state }) => { live.textContent = { healthy: 'Connected. Visitors can get in.', degraded: 'Connected, but part of the connection is down.' }[state] || 'Not connected yet. This can take a minute after turning it on.'; }).catch((e) => { live.textContent = e.message; });
    return $('div', { class: 'card stack', style: 'max-width: 680px' }, $('h2', {}, 'Cloudflare'), live, $('p', {}, 'Your domains: ' + now.domains.join(', ')),
      $('p', { class: 'small muted' }, 'To publish a website, open it and choose Public.'),
      left(twoStep('Disconnect', 'Yes, disconnect it. Every website becomes private', () => act(() => api('DELETE', '/api/sites/cloudflare'), 'Cloudflare is disconnected, and every website is private.'), 'btn')));
  }
  const token = $('input', { type: 'password', autocomplete: 'off', maxLength: 200, required: true });
  const go_ = $('button', { class: 'btn blue', type: 'submit', style: 'align-self: flex-start' }, 'Connect');
  const err = $('p', { class: 'error', role: 'alert', hidden: true });
  const link = (href, text) => $('a', { href, target: '_blank', rel: 'noopener' }, text);
  return $('form', { class: 'card stack', style: 'max-width: 680px', onsubmit: async (e) => {
    e.preventDefault(); go_.disabled = true; go_.textContent = 'Connecting'; err.hidden = true;
    try { await api('POST', '/api/sites/cloudflare', { text: token.value.trim() }); S.notice = { text: 'Cloudflare is connected. Open a website and choose Public to publish it.' }; render(); }
    catch (ex) { go_.disabled = false; go_.textContent = 'Connect'; err.hidden = false; err.textContent = ex.message; }
  } }, $('h2', {}, 'Put websites on the internet'),
  $('p', {}, 'Cloudflare passes visitors to this server. It\'s free, no port is opened on your router, and nobody sees your home\'s address.'),
  $('ol', { style: 'margin: 0; padding-left: 22px; display: grid; gap: 8px' },
    $('li', {}, 'Add your domain at ', link('https://dash.cloudflare.com/', 'Cloudflare'), ' and wait until it says Active.'),
    $('li', {}, 'Open ', link('https://dash.cloudflare.com/profile/api-tokens', 'API tokens'), ', choose Create Token, then Create Custom Token.'),
    $('li', {}, 'Give it these three permissions:', $('ul', { style: 'margin: 6px 0 0; padding-left: 20px' }, ['Account, Cloudflare Tunnel, Edit', 'Zone, Zone, Read', 'Zone, DNS, Edit'].map((t) => $('li', {}, t)))),
    $('li', {}, 'Paste the token here. It stays on this server.')),
  $('label', { class: 'field' }, $('span', {}, 'API token'), token), err, go_);
}

// ---------- New website ----------
async function siteNew() {
  const { state } = await api('GET', '/api/sites');
  if (state !== 'on') return (await siteList())[1];
  const pools = (await api('GET', '/api/sites/pools')).pools;
  const f = { name: '', kind: 'files', image: '', pool: (pools.find((p) => p.id !== 'main') || { id: 'main' }).id };
  const err = $('p', { class: 'error', role: 'alert', hidden: true }), more = $('div', { class: 'stack' });
  const name = $('input', { type: 'text', required: true, maxLength: 40, oninput: () => { f.name = name.value; } });
  const b = $('button', { class: 'btn blue', type: 'submit', style: 'align-self: flex-start' }, 'Make the website');
  const draw = () => {
    const image = $('input', { type: 'text', value: f.image, maxLength: 200, placeholder: 'For example, ghost:5-alpine', oninput: () => { f.image = image.value.trim(); } });
    more.replaceChildren(...{
      files: [$('p', { class: 'small muted' }, 'HTML, CSS, JavaScript and pictures. You upload them on the next page, as files, a folder or a .zip.')],
      wordpress: [$('p', { class: 'small muted' }, 'The first start takes a few minutes. Then you choose its language and your own sign-in there.')],
      app: [$('p', { class: 'small muted' }, 'Upload a project with a package.json (Node), an app.py (Python) or a Dockerfile on the next page. Or type the name of a ready image:'),
        $('label', { class: 'field' }, $('span', {}, 'Image, if you don\'t upload a project'), image)],
      cloud: [$('div', { class: 'row', style: 'flex-wrap: nowrap' }, cloudTile(), $('p', { class: 'small muted' }, 'You upload kuraboshi-cloud.zip on the next page, and fill in its settings there.')),
        pools.length > 1 && pick('Where it keeps customers\' files', pools.map(poolRoom), f.pool, (x) => { f.pool = x; })].filter(Boolean),
    }[f.kind]);
  };
  draw();
  return $('form', { class: 'card stack', style: 'max-width: 620px', onsubmit: async (e) => {
    e.preventDefault(); b.disabled = true; b.textContent = 'Making it';
    try {
      const v = await api('POST', '/api/sites', { ...f, image: f.kind === 'app' ? f.image : '', pool: f.kind === 'cloud' ? f.pool : null });
      S.site = v.id; S.sitetab = v.empty ? 'files' : 'overview'; S.page = 'site'; S.notice = { text: v.name + (v.empty ? ' is made. Upload its files next.' : ' is being set up. Follow along below.') }; render();
    } catch (ex) { b.disabled = false; b.textContent = 'Make the website'; err.hidden = false; err.textContent = ex.message; }
  } }, $('label', { class: 'field' }, $('span', {}, 'Name'), name), pick('What it is', Object.entries(SITE_KIND), f.kind, (x) => { f.kind = x; draw(); }), more, err, b);
}

// ---------- One website ----------
async function sitePage() {
  if (!S.site) { S.page = 'sites'; return hostPage('sites'); }
  let v;
  try { v = await api('GET', '/api/sites/' + S.site); } catch (e) { S.site = null; S.page = 'sites'; S.notice = { text: e.message, bad: true }; return hostPage('sites'); }
  const tabs = [['overview', 'Overview'], v.kind !== 'wordpress' && !v.image && ['files', 'Files'], ['settings', 'Settings'], ['public', 'Public'], ['backups', 'Backups']].filter(Boolean);
  if (!tabs.some((t) => t[0] === S.sitetab)) S.sitetab = v.empty ? 'files' : 'overview';
  const body = await { overview: siteOverview, files: siteFiles, settings: siteSettings, public: sitePublic, backups: siteBackups }[S.sitetab](v);
  return [$('button', { class: 'btn link', style: 'align-self: flex-start', onclick: () => go('sites') }, 'Back to Hosting'),
    $('div', { class: 'row' }, siteTile(v.kind), $('div', { class: 'grow' }, $('h1', { style: 'font-size: 28px' }, v.name), $('span', { class: 'muted' }, SITE_KIND[v.kind])),
      $('div', { class: 'tabs many', role: 'group', 'aria-label': 'This website' }, tabs.map(([k, label]) => $('button', { 'aria-pressed': String(S.sitetab === k), onclick: () => { S.sitetab = k; S.notice = null; render(); } }, label)))),
    noticeBar(), v.trouble && $('p', { class: 'error', role: 'alert' }, 'The last backup job didn\'t work: ' + v.trouble), ...body];
}

async function siteOverview(v) {
  const log = $('div', { class: 'log', role: 'log', 'aria-label': 'What the website says' }), use = $('div', {});
  const paint = (c) => {
    if (c.state !== v.state) { render(); return; }
    const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.textContent = c.lines.join('\n') || 'Nothing yet.';
    if (atEnd) log.scrollTop = log.scrollHeight;
    use.replaceChildren(meter('Memory', siteUp(v) ? size(c.used) + ' of ' + siteMem(v.memory) : 'Stopped', c.used / (v.memory * 1048576)));
  };
  paint(await api('GET', '/api/sites/' + v.id + '/log'));
  S.timer = setInterval(async () => { try { paint(await api('GET', '/api/sites/' + v.id + '/log')); } catch (e) { /* next time */ } }, 3000);
  setTimeout(() => { log.scrollTop = log.scrollHeight; });
  return [$('div', { class: 'two' },
    $('div', { class: 'card stack' }, $('div', { class: 'row' }, siteState(v), $('span', { class: 'grow' }), siteButtons(v)), log),
    $('div', { class: 'stack' },
      $('div', { class: 'card stack' }, $('h2', {}, 'Open it'),
        v.host && $('p', {}, 'On the internet: ', siteLink(siteAt(v))), $('p', {}, 'At home and through Tailscale: ', siteLink(siteHome(v))),
        !v.host && $('p', { class: 'small muted' }, 'It\'s private. Anyone on your home network can open it, and nobody from the internet.'),
        v.kind === 'wordpress' && $('p', { class: 'small muted' }, 'Open it and finish WordPress\'s own setup first. If you will publish it, do that before you write, so the links in it are right.')),
      v.kind === 'cloud' && v.state === 'running' && siteCloud(v),
      $('div', { class: 'card stack' }, $('h2', {}, 'Right now'), use)))];
}

function siteCloud(v) {
  const email = $('input', { type: 'text', inputMode: 'email', autocomplete: 'off', 'aria-label': 'Your email', placeholder: 'Your email' }), out = $('div', { class: 'stack', role: 'status' });
  const ask = async (b, action) => {
    b.disabled = true;
    try {
      const r = await api('POST', '/api/sites/' + v.id + '/cloud', { action, email: email.value.trim() });
      out.replaceChildren(r.link ? $('p', {}, 'Open this link and choose your password: ', $('a', { href: r.link, target: '_blank', rel: 'noopener', style: 'overflow-wrap: anywhere' }, r.link)) : $('pre', { class: 'small', style: 'white-space: pre-wrap; margin: 0' }, r.text));
    } catch (ex) { out.replaceChildren($('p', { class: 'error' }, ex.message)); }
    b.disabled = false;
  };
  return $('div', { class: 'card stack' }, $('div', { class: 'row' }, cloudTile(), $('h2', {}, 'Kuraboshi Cloud')), $('p', { class: 'small muted' }, 'Make your own sign-in for running the site.'), email,
    $('div', { class: 'row' }, $('button', { class: 'btn blue', onclick: (e) => ask(e.currentTarget, 'owner') }, 'Get my link'), $('button', { class: 'btn', onclick: (e) => ask(e.currentTarget, 'prices') }, 'Make the plans in Stripe')), out);
}

async function siteFiles(v) {
  const base = '/api/sites/' + v.id + '/files';
  const now = await api('GET', base);
  const status = $('p', { role: 'status', class: 'small muted', hidden: true });
  const send = async (list) => {
    const files = [...list];
    if (!files.length) return;
    const batch = [...crypto.getRandomValues(new Uint8Array(8))].map((x) => x.toString(16).padStart(2, '0')).join('');
    status.hidden = false;
    document.querySelectorAll('.sends button').forEach((b) => { b.disabled = true; });
    try {
      for (const [i, f] of files.entries()) {
        status.textContent = 'Uploading ' + (i + 1) + ' of ' + files.length + ': ' + f.name + ', ' + size(f.size);
        await api('PUT', base + '?batch=' + batch + '&path=' + encodeURIComponent(f.webkitRelativePath || f.name), f);
      }
      status.textContent = 'Putting it in place.';
      await api('POST', base, { text: batch });
      S.sitetab = 'overview'; S.notice = { text: 'The new files are in place, and ' + v.name + ' is starting.' }; render();
    } catch (ex) { fail(ex); }
  };
  const picker = (extra) => { const i = $('input', { type: 'file', hidden: true, ...extra, onchange: () => send(i.files) }); return i; };
  const zip = picker({ accept: '.zip' }), some = picker({ multiple: true }), folder = picker({});
  folder.webkitdirectory = true;
  return [$('div', { class: 'card stack' }, $('h2', {}, now.count ? 'Replace its files' : 'Upload its files'),
    $('p', { class: 'muted' }, { files: 'It needs an index.html at the top. That\'s the page it opens with.', app: 'Upload the whole project, without node_modules. It needs a package.json, an app.py or a Dockerfile.', cloud: 'Upload kuraboshi-cloud.zip as you got it.' }[v.kind]),
    $('div', { class: 'row sends' }, $('button', { class: 'btn blue', onclick: () => zip.click() }, 'Upload a .zip'), v.kind !== 'cloud' && $('button', { class: 'btn', onclick: () => folder.click() }, 'Upload a folder'),
      v.kind === 'files' && $('button', { class: 'btn', onclick: () => some.click() }, 'Upload files')), zip, some, folder, status,
    now.count > 0 && $('p', { class: 'small muted' }, 'An upload takes the place of everything that is here now. What visitors or the app saved stays.')),
  now.count > 0 && $('div', { class: 'card stack' }, $('h2', {}, now.count + (now.count === 1 ? ' file, ' : ' files, ') + size(now.size)),
    $('div', { class: 'scroll', style: 'max-height: 420px; overflow: auto' }, $('table', {}, $('thead', {}, $('tr', {}, $('th', {}, 'Name'), $('th', { class: 'num' }, 'Size'), $('th', {}, 'Changed'))),
      $('tbody', {}, now.files.map((f) => $('tr', {}, $('td', { class: 'name' }, f.path), $('td', { class: 'num muted' }, size(f.size)), $('td', { class: 'muted' }, when(f.at))))))),
    now.count > now.files.length && $('p', { class: 'small muted' }, 'And ' + (now.count - now.files.length) + ' more.'))].filter(Boolean);
}

const poolRoom = (p) => [p.id, p.name + (p.free != null ? ', ' + size(p.free) + ' free' : '')];
// Which pool holds what Kuraboshi Cloud saves.
function sitePlace(v) {
  const at = v.place, moving = v.doing === 'move', others = at.pools.filter((p) => p.id !== at.pool);
  if (moving) S.timer = setInterval(async () => { try { const now = await api('GET', '/api/sites/' + v.id); if (now.state !== v.state || now.place.step !== at.step) render(); } catch (e) { /* next time */ } }, 4000);
  let to = (others.find((p) => p.id !== 'main') || others[0] || {}).id;
  return $('div', { class: 'card stack' }, $('h2', {}, 'Where its files are'),
    $('p', { role: 'status' }, moving ? 'Moving to ' + at.to + ': ' + at.step.toLowerCase() + '. The website is off until this is done.' : at.name),
    !at.here && $('p', { class: 'error', role: 'alert' }, 'This pool isn\'t there right now, so the website can\'t start. Look at Storage.'),
    at.error && $('p', { class: 'error', role: 'alert' }, at.error),
    !moving && at.here && (others.length ? [pick('Move them to', others.map(poolRoom), to, (x) => { to = x; }),
      $('p', { class: 'small muted' }, 'The accounts, files and nightly copy all move. The website is off meanwhile, and a lot of data can take hours.'),
      left(twoStep('Move its files', 'Yes, turn it off and move them', () => act(() => api('POST', '/api/sites/' + v.id + '/move', { pool: to }), 'Moving its files. The website is off until that is done.'), 'btn'))]
      : $('p', { class: 'small muted' }, 'To give it drives of its own, make a pool on the Storage page and tick Only for Kuraboshi Cloud.')));
}

const siteMem = (mb) => (mb < 1024 ? mb + ' MB' : mb / 1024 + ' GB');
async function siteSettings(v) {
  const b = {};
  const text = (key, label, extra) => { const i = $('input', { type: 'text', value: String(v[key]), oninput: () => { b[key] = key === 'listen' ? Number(i.value) || 0 : i.value; }, ...extra }); return $('label', { class: 'field' }, $('span', {}, label), i); };
  const spa = $('input', { type: 'checkbox', checked: v.spa, onchange: () => { b.spa = spa.checked; } });
  const env = (v.kind === 'cloud' ? v.fields : v.env).map((e) => ({ ...e }));
  const changed = () => { b.env = env.map((e) => ({ key: e.key, value: e.value })); };
  const cloudFields = () => env.map((e) => { const i = $('input', { type: e.hidden ? 'password' : 'text', autocomplete: 'off', value: e.value, placeholder: e.hidden && e.set ? 'Saved. Type to change it' : '', oninput: () => { e.value = i.value; changed(); } }); return $('label', { class: 'field' }, $('span', {}, e.label), i); });
  const rows = $('div', { class: 'stack', style: 'gap: 8px' });
  const drawEnv = () => rows.replaceChildren(...env.map((e, n) => {
    const k = $('input', { type: 'text', value: e.key, placeholder: 'NAME', 'aria-label': 'Name of setting ' + (n + 1), style: 'font: 14px var(--mono)', oninput: () => { e.key = k.value.trim(); changed(); } });
    const x = $('input', { type: e.hidden ? 'password' : 'text', autocomplete: 'off', value: e.value, placeholder: e.hidden ? 'Saved' : 'Value', 'aria-label': 'Value of setting ' + (n + 1), style: 'font: 14px var(--mono)', oninput: () => { e.value = x.value; changed(); } });
    return $('div', { class: 'row', style: 'flex-wrap: nowrap' }, $('div', { class: 'grow' }, k), $('div', { class: 'grow' }, x), $('button', { class: 'btn link', 'aria-label': 'Remove ' + (e.key || 'this setting'), onclick: () => { env.splice(n, 1); changed(); drawEnv(); } }, 'Remove'));
  }), $('button', { class: 'btn', style: 'align-self: flex-start', onclick: () => { env.push({ key: '', value: '' }); drawEnv(); } }, 'Add a setting'));
  if (v.kind === 'app') drawEnv();
  const keep = $('input', { type: 'text', value: (v.keep || []).join(', '), oninput: () => { b.keep = keep.value.split(','); } });
  const fits = v.sizes.filter((m) => v.kind !== 'wordpress' || m >= 512);
  return [$('div', { class: 'two' },
    $('div', { class: 'card stack' }, $('h2', {}, 'Settings'), text('name', 'Name', { maxLength: 40 }),
      pick('Most memory it may use', fits.map((m) => [String(m), siteMem(m)]), String(v.memory), (x) => { b.memory = Number(x); }),
      v.kind === 'files' && $('label', { class: 'row', style: 'min-height: 44px; flex-wrap: nowrap' }, spa, $('span', {}, 'It\'s a single-page app, such as React or Vue. Every address shows index.html')),
      v.kind === 'app' && [text('image', 'Ready image, if you don\'t upload a project', { maxLength: 200, placeholder: 'For example, ghost:5-alpine' }), text('command', 'Start command, if the usual one isn\'t right', { maxLength: 500, placeholder: 'For example, node server.js' }),
        text('listen', 'Port the app listens on. It gets this as PORT', { inputMode: 'numeric' }), $('label', { class: 'field' }, $('span', {}, 'Folders in the app to keep, with commas between'), keep),
        $('p', { class: 'small muted' }, 'Anything the app saves outside these folders is gone when it restarts.'),
        $('h2', {}, 'What the app is told'), $('p', { class: 'small muted' }, 'It reads these from its environment, like DATABASE_URL. Keys and passwords aren\'t shown again.'), rows],
      v.kind === 'cloud' && cloudFields(),
      $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: () => act(() => api('PUT', '/api/sites/' + v.id, b), siteUp(v) ? 'Saved. It is starting again with your changes.' : 'Saved.') }, 'Save')),
    $('div', { class: 'stack' }, v.place && sitePlace(v),
      $('div', { class: 'card stack' }, $('h2', {}, 'Newer version'), $('p', { class: 'small muted' }, { files: 'Gets the newest web server program.', wordpress: 'Gets the newest PHP and database. WordPress itself and its plugins update in its own pages.', app: 'Gets the newest image, or builds your project again on the newest Node or Python.', cloud: 'Builds it again on the newest Python. For a new version of Kuraboshi Cloud, upload its .zip under Files.' }[v.kind]),
        $('button', { class: 'btn', style: 'align-self: flex-start', disabled: v.empty, onclick: () => siteDo(v.id, 'update', 'Getting the newest. It starts again by itself.') }, 'Update and restart')),
      $('div', { class: 'card stack' }, $('h2', {}, 'Delete this website'), $('p', { class: 'small muted' }, 'Removes it, everything saved in it, and its backups for good.'),
        left(twoStep('Delete website', 'Yes, delete it for good', async () => { try { await api('DELETE', '/api/sites/' + v.id); S.site = null; S.page = 'sites'; S.notice = { text: v.name + ' was deleted.' }; render(); } catch (ex) { fail(ex); } })))))];
}

async function sitePublic(v) {
  const { cloudflare } = await api('GET', '/api/sites');
  if (!cloudflare) return [cfCard(null)];
  if (v.host) return [$('div', { class: 'card stack', style: 'max-width: 680px' }, $('h2', {}, 'This website is public'), $('p', {}, 'Anyone can open ', siteLink(siteAt(v))),
    !siteUp(v) && $('p', { class: 'practice' }, 'It\'s off right now, so visitors get an error.'),
    $('p', { class: 'small muted' }, 'A new address can take a few minutes to work everywhere.'), left(twoStep('Make it private', 'Yes, take it off the internet', () => act(() => api('DELETE', '/api/sites/' + v.id + '/public'), v.name + ' is private again.'), 'btn')))];
  const f = { front: 'www', domain: cloudflare.domains[0] };
  const front = $('input', { type: 'text', value: f.front, autocomplete: 'off', maxLength: 63, oninput: () => { f.front = front.value.trim(); show(); } }), shown = $('b', {});
  const host = () => (f.front ? f.front + '.' : '') + f.domain;
  const show = () => { shown.textContent = 'https://' + host(); };
  show();
  return [$('div', { class: 'card stack', style: 'max-width: 680px' }, $('h2', {}, 'Publish it'), $('p', { class: 'muted' }, 'Right now only your home network and your own devices can open it.'),
    $('label', { class: 'field' }, $('span', {}, 'Name in front of the domain. Leave it empty for the domain itself'), front), pick('Domain', cloudflare.domains, f.domain, (x) => { f.domain = x; show(); }), $('p', {}, 'Address: ', shown),
    v.kind === 'cloud' && $('p', { class: 'practice' }, 'Selling storage is a business. Get the OK from your internet provider and your landlord first.'),
    left(twoStep('Publish', 'Yes, let anyone open it', () => act(() => api('POST', '/api/sites/' + v.id + '/public', { text: host() }), v.name + ' is public at ' + host() + '. Give it a few minutes.'), 'btn blue')))];
}

function cloudBackups(v, base, n) {
  if (n.doing) S.timer = setInterval(async () => { try { if (!(await api('GET', base)).night.doing) render(); } catch (e) { /* next time */ } }, 5000);
  return [$('div', { class: 'card stack', style: 'max-width: 680px' }, $('div', { class: 'row', style: 'justify-content: space-between' }, $('h2', {}, 'Nightly copy'),
    $('button', { class: 'btn blue', disabled: n.doing || v.state !== 'running', onclick: () => act(() => api('POST', base), 'Copying what is new. The website stays on.') }, 'Copy now')),
  $('p', { role: 'status' }, n.doing ? 'Copying what is new. The website stays on.' : n.at ? 'Last copy: ' + when(n.at) : 'No copy yet. The first one starts by itself once the website runs.'),
  n.checked && !n.damage && $('p', { class: 'small muted' }, 'Every file in it was opened and is fine, ' + when(n.checked)),
  n.error && $('p', { class: 'error' }, 'The last try didn\'t work: ' + n.error), n.damage && $('p', { class: 'error', style: 'white-space: pre-wrap' }, n.damage),
  $('p', { class: 'muted' }, 'Each night it copies the accounts and the new files, and once a week it opens every copied file. Files that were deleted stay in the copy for a week. It needs as much room again as the files do.'),
  $('p', { class: 'practice' }, 'This copy is on the same drives as the website. It helps after a mistake, and not when the drives or the server are lost. Before you sell anything, keep a second copy in another place, and a copy of master.key away from this server. The README of Kuraboshi Cloud says how.'))];
}

async function siteBackups(v) {
  const base = '/api/sites/' + v.id + '/copies';
  const { copies, night } = await api('GET', base);
  if (!copies) return cloudBackups(v, base, night);
  if (v.state === 'busy') S.timer = setInterval(async () => { try { if ((await api('GET', '/api/sites/' + v.id)).state !== 'busy') render(); } catch (e) { /* next time */ } }, 3000);
  return [$('div', { class: 'card stack', style: 'max-width: 760px' }, $('div', { class: 'row', style: 'justify-content: space-between' }, $('h2', {}, 'Backups'),
    $('button', { class: 'btn blue', disabled: v.state === 'busy' || v.empty, onclick: () => act(() => api('POST', base), 'Making a backup. The website is off for a moment.') }, 'Back up now')),
  v.state === 'busy' && $('p', { role: 'status', class: 'muted' }, v.doing === 'back' ? 'Going back to a backup.' : 'Making a backup.'),
  copies.length ? copies.map((c) => $('div', { class: 'row' }, $('span', { class: 'grow' }, when(c.at), $('br'), $('span', { class: 'small muted' }, size(c.size))),
    twoStep('Go back', 'Yes, go back to it', () => act(() => api('POST', base + '/' + c.id), 'Going back. What changed since then is lost.'), 'btn'), twoStep('Delete', 'Yes, delete', () => act(() => api('DELETE', base + '/' + c.id), 'Backup deleted.'), 'btn link')))
    : $('p', { class: 'muted' }, 'No backups yet.'),
  $('p', { class: 'small muted' }, 'The website is off while a backup is made. The newest 5 are kept, on this server.'))];
}
