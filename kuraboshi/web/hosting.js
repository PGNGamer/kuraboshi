// Game hosting pages. Uses the helpers from app.js ($, api, S, render, go, fail, noticeBar, when, size, svg).
'use strict';

const isOwner = (p, me) => me.level === 'owner';
const HOSTING_PAGES = [
  ['overview', 'Overview', isOwner, hOverview],
  ['customers', 'Customers', isOwner, hCustomers],
  ['games', 'Games', isOwner, hGames],
  ['servers', (me) => (me.level === 'owner' ? 'My own servers' : 'My servers'), () => true, hServers],
  ['new', 'New server', () => true, hNew],
  ['server', null, () => true, hServer],
  ['health', 'Drives and heat', (p) => p.health, healthPage],
];

function nokazeMark() {
  const NS = 'http://www.w3.org/2000/svg';
  const s = document.createElementNS(NS, 'svg');
  s.setAttribute('viewBox', '0 0 30 30'); s.setAttribute('aria-hidden', 'true');
  const r = document.createElementNS(NS, 'rect');
  r.setAttribute('width', '30'); r.setAttribute('height', '30'); r.setAttribute('rx', '9'); r.setAttribute('fill', '#7EE0A1');
  const p = document.createElementNS(NS, 'path');
  p.setAttribute('d', 'M9 21V9l12 12V9'); p.setAttribute('fill', 'none'); p.setAttribute('stroke', '#0B2416');
  p.setAttribute('stroke-width', '3.2'); p.setAttribute('stroke-linecap', 'round'); p.setAttribute('stroke-linejoin', 'round');
  s.append(r, p);
  return s;
}

const initials = (n) => n.replace(/[^A-Za-z0-9 ]/g, '').split(' ').filter(Boolean).slice(0, 2).map((w) => w[0]).join('').toUpperCase();
const tile = (game, tint) => $('span', { class: 'tile', 'aria-hidden': 'true', style: 'background:' + tint }, initials(game));
const cloudTile = () => $('span', { class: 'tile cloud', 'aria-hidden': 'true' }, $('img', { src: '/cloud.svg', alt: '' }));
const pill = (on) => $('span', { class: 'pill' + (on ? ' on' : '') }, on ? 'Running' : 'Stopped');
const money = (usd) => (usd ? '$' + usd + ' a month' : 'Free');
const kindOf = (v) => v.game + (v.flavor ? ', ' + v.flavor + ' ' + v.version : '') + ', ' + v.size + ' GB';
function meter(label, text, part) {
  return $('div', {},
    $('div', { class: 'row small', style: 'justify-content: space-between' }, $('span', { class: 'muted' }, label), $('span', {}, text)),
    $('div', { class: 'bar', style: 'margin-top: 6px' }, $('i', { style: 'width:' + Math.round(100 * Math.min(1, part)) + '%;' + (part > 0.85 ? 'background: var(--warn)' : '') })));
}
async function act(fn, done) {
  try { const r = await fn(); if (done) S.notice = { text: typeof done === 'function' ? done(r) : done }; render(); }
  catch (ex) { fail(ex); }
}
function twoStep(label, sure, fn, cls) {
  let armed = false;
  const b = $('button', { class: cls || 'btn danger', onclick: () => { if (!armed) { armed = true; b.textContent = sure; } else fn(); } }, label);
  return b;
}
const power = (id, action, text) => act(() => api('POST', '/api/h/servers/' + id + '/power', { action }), text);
const openServer = (id, tab) => { S.sid = id; S.stab = tab || 'console'; go('server'); };

// ---------- My servers ----------
async function hServers() {
  const me = S.state.me;
  const { servers, suspended } = await api('GET', '/api/h/servers');
  const running = servers.filter((v) => v.running).length;
  return [
    $('div', { class: 'row' },
      $('div', { class: 'grow' }, $('h1', {}, me.level === 'owner' ? 'My own servers' : 'My servers'),
        $('p', { class: 'muted' }, me.level === 'owner'
          ? 'Free for you. They use ' + servers.reduce((a, v) => a + v.size, 0) + ' GB of the memory you could sell to customers.'
          : servers.length + (servers.length === 1 ? ' server, ' : ' servers, ') + running + ' running')),
      $('button', { class: 'btn blue', onclick: () => go('new') }, 'New server')),
    noticeBar(),
    suspended && $('p', { class: 'error', role: 'alert' }, 'Your account is suspended, so your servers are stopped. Ask the owner.'),
    servers.length ? $('div', { class: 'servers' }, servers.map((v) => $('div', { class: 'card stack' },
      $('div', { class: 'row', style: 'flex-wrap: nowrap' }, tile(v.game, v.tint),
        $('div', { class: 'grow' },
          $('button', { class: 'namelink', style: 'padding: 0; font: 600 18px var(--display)', onclick: () => openServer(v.id) }, v.name),
          $('div', { class: 'small muted' }, kindOf(v) + ', ' + money(v.price).toLowerCase())),
        pill(v.running)),
      $('div', { class: 'addr' }, $('span', { class: 'grow', style: 'overflow: hidden; text-overflow: ellipsis' }, v.address),
        $('button', { class: 'btn link', 'aria-label': 'Copy the address of ' + v.name, onclick: async () => {
          try { await navigator.clipboard.writeText(v.address); S.notice = { text: 'Copied ' + v.address }; }
          catch (e) { S.notice = { text: 'Select the address and copy it by hand: ' + v.address }; }
          render();
        } }, 'Copy')),
      meter('Players', v.running ? v.players + ' of ' + v.max_players + ' online' : 'Stopped', v.players / v.max_players),
      meter('Memory', v.mem + ' of ' + v.size + ' GB', v.mem / v.size),
      $('div', { class: 'row' },
        v.running ? $('button', { class: 'btn', onclick: () => power(v.id, 'stop', v.name + ' is stopped.') }, 'Stop')
          : $('button', { class: 'btn blue', disabled: v.suspended, onclick: () => power(v.id, 'start', v.name + ' is started.') }, 'Start'),
        $('button', { class: 'btn', disabled: !v.running, onclick: () => power(v.id, 'restart', v.name + ' was restarted.') }, 'Restart'),
        $('button', { class: 'btn', style: 'margin-left: auto', onclick: () => openServer(v.id) }, 'Open')))))
      : $('p', { class: 'muted' }, 'No servers yet. Use New server to make one.'),
  ];
}

// ---------- New server ----------
async function hNew() {
  const { games, sizes, left, free } = await api('GET', '/api/h/games');
  const f = { q: '', game: games[0], flavor: '', version: '', size: 8, name: '' };
  const steps = $('div', { class: 'stack' });
  const sum = $('div', { class: 'hero' });
  const fits = (z) => z.gb >= f.game.min_gb && z.gb <= left;
  const draw = () => {
    const g = f.game;
    if (g.flavors) { f.flavor = f.flavor || g.flavors[0]; f.version = f.version || g.versions[0]; } else { f.flavor = f.version = ''; }
    const ok = sizes.filter(fits);
    if (!ok.some((z) => z.gb === f.size)) f.size = ok.length ? ok[0].gb : 0;
    const shown = games.filter((x) => x.name.toLowerCase().includes(f.q.trim().toLowerCase()));
    const chips = (label, list, cur, set) => $('div', { class: 'row' }, $('span', { class: 'muted' }, label),
      $('div', { class: 'tabs', role: 'group', 'aria-label': label }, list.map((x) =>
        $('button', { 'aria-pressed': String(x === cur), onclick: () => { set(x); draw(); } }, x))));
    const find = $('input', { type: 'text', placeholder: 'Search games', value: f.q, 'aria-label': 'Search games', style: 'max-width: 240px; border-radius: 24px',
      oninput: () => { f.q = find.value; draw(); document.getElementById('gfind').focus(); } });
    find.id = 'gfind';
    const name = $('input', { type: 'text', placeholder: 'For example, Friday night server', value: f.name, maxLength: 40, style: 'max-width: 460px',
      'aria-label': 'Server name', oninput: () => { f.name = name.value; top.textContent = f.name.trim() || 'Your new server'; } });
    steps.replaceChildren(
      $('div', { class: 'card stack' },
        $('div', { class: 'row', style: 'justify-content: space-between' }, $('h2', {}, '1. Game'), find),
        shown.length ? $('div', { class: 'picks' }, shown.map((x) =>
          $('button', { class: 'pick', 'aria-pressed': String(x === g), onclick: () => { f.game = x; f.flavor = f.version = ''; draw(); } },
            tile(x.name, x.tint), $('span', {}, $('b', {}, x.name), $('br'), $('span', { class: 'small muted' }, x.kind + (x.offered ? '' : ', hidden from customers'))))))
          : $('p', { class: 'muted' }, 'No game by that name yet.'),
        g.flavors && chips('Kind of ' + g.name, g.flavors, f.flavor, (x) => { f.flavor = x; }),
        g.flavors && chips('Version', g.versions, f.version, (x) => { f.version = x; })),
      $('div', { class: 'card stack' }, $('h2', {}, '2. Size'),
        $('div', { class: 'picks' }, sizes.map((z) =>
          $('button', { class: 'pick', style: 'flex-direction: column; align-items: flex-start; gap: 2px; min-height: 110px', disabled: !fits(z),
            'aria-pressed': String(z.gb === f.size), onclick: () => { f.size = z.gb; draw(); } },
            $('b', { style: 'font: 700 24px var(--display)' }, z.gb + ' GB'),
            $('span', { class: 'small muted' }, z.gb < g.min_gb ? 'Too small for this game' : z.gb > left ? 'More than the ' + left + ' GB left' : z.fit),
            $('b', { style: 'margin-top: auto' }, money(z.price)))))),
      $('div', { class: 'card stack' }, $('h2', {}, '3. Name'), name));
    const z = sizes.find((x) => x.gb === f.size);
    const top = $('b', {}, f.name.trim() || 'Your new server');
    sum.replaceChildren(top,
      $('span', { style: 'font: 700 28px/1.1 var(--display)' }, g.name + (f.flavor ? ', ' + f.flavor : '')),
      z ? $('span', {}, z.gb + ' GB of memory, ' + z.fit.toLowerCase()) : $('span', {}, 'No size fits right now.'),
      $('b', { style: 'font: 700 24px var(--display)' }, z ? money(z.price) : ''),
      $('span', { class: 'small' }, free ? 'Leaves ' + (left - (z ? z.gb : 0)) + ' GB to sell to customers. Backups every day are included.'
        : 'Backups every day are included. Taking payment is not built yet, so nothing is charged.'),
      $('button', { class: 'btn', disabled: !z, onclick: async () => {
        try {
          const v = await api('POST', '/api/h/servers', { name: f.name, game: g.name, size: f.size, flavor: f.flavor, version: f.version });
          S.notice = { text: v.name + ' is made and starting.' }; S.sid = v.id; S.stab = 'console'; S.page = 'server'; render();
        } catch (ex) { fail(ex); }
      } }, 'Create server'));
  };
  draw();
  return [
    $('div', {}, $('h1', {}, free ? 'New server of your own' : 'New server'),
      $('p', { class: 'muted' }, free ? 'Free for you, at any size that fits. It uses memory you could otherwise sell to customers.' : 'Pick a game and a size.')),
    noticeBar(),
    $('div', { class: 'two' }, steps, sum),
  ];
}

// ---------- One server ----------
async function hServer() {
  if (!S.sid) { S.page = 'servers'; return hServers(); }
  const id = S.sid;
  const v = await api('GET', '/api/h/servers/' + id);
  const tabs = [['console', 'Console'], ['mods', 'Mods'], ['backups', 'Backups']].filter((t) => t[0] !== 'mods' || v.flavor);
  if (!tabs.some((t) => t[0] === S.stab)) S.stab = 'console';
  const head = [
    $('button', { class: 'btn link', style: 'align-self: flex-start', onclick: () => go('servers') }, 'Back to my servers'),
    $('div', { class: 'row' }, tile(v.game, v.tint),
      $('div', { class: 'grow' }, $('h1', { style: 'font-size: 28px' }, v.name),
        $('span', { class: 'muted' }, kindOf(v) + ', ' + money(v.price).toLowerCase() + (S.state.me.name !== v.who ? ', belongs to ' + v.who : ''))),
      $('div', { class: 'tabs', role: 'group', 'aria-label': 'This server' }, tabs.map(([k, label]) =>
        $('button', { 'aria-pressed': String(S.stab === k), onclick: () => { S.stab = k; S.notice = null; render(); } }, label)))),
    noticeBar(),
    v.restart_needed && $('div', { class: 'practice row', role: 'status' },
      $('span', { class: 'grow' }, 'Changes are waiting. They take effect when the server restarts.'),
      $('button', { class: 'btn blue', onclick: () => power(id, 'restart', v.name + ' was restarted with your changes.') }, 'Restart to apply')),
  ];
  const body = S.stab === 'mods' ? await modsTab(v) : S.stab === 'backups' ? await backupsTab(v) : await consoleTab(v);
  return head.concat(body);
}

async function consoleTab(v) {
  const id = v.id;
  const log = $('div', { class: 'log', role: 'log', 'aria-label': 'Server messages' });
  const meters = $('div', { class: 'stack' });
  const people = $('div', { class: 'stack', style: 'gap: 6px' });
  const title = $('h2', {}, 'Players');
  const paint = (c) => {
    const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.textContent = c.running ? c.lines.join('\n') : 'The server is stopped.';
    if (atEnd) log.scrollTop = log.scrollHeight;
    meters.replaceChildren(
      meter('Memory', c.running ? c.usage.mem + ' of ' + v.size + ' GB' : 'Stopped', c.usage.mem / v.size),
      meter('Processor', c.running ? c.usage.cpu + '%' : 'Stopped', c.usage.cpu / 100));
    title.textContent = c.running ? c.players.length + ' of ' + v.max_players + ' players online' : 'Players';
    people.replaceChildren(...(c.players.length ? c.players.map((n) => $('div', { class: 'row' },
      $('span', { class: 'tile', 'aria-hidden': 'true', style: 'width: 34px; height: 34px; background: #30343D; font-size: 14px' }, n[0].toUpperCase()),
      $('span', { class: 'grow' }, n),
      $('button', { class: 'btn link', style: 'color: var(--warn)', 'aria-label': 'Kick ' + n,
        onclick: async () => { try { paint(await api('POST', '/api/h/servers/' + id + '/kick', { name: n })); } catch (ex) { fail(ex); } } }, 'Kick')))
      : [$('p', { class: 'muted' }, c.running ? 'Nobody is online.' : 'The server is stopped.')]));
  };
  paint(await api('GET', '/api/h/servers/' + id + '/console'));
  log.scrollTop = log.scrollHeight;
  // Keep the console fresh while this page is open. render() stops the timer.
  S.timer = setInterval(async () => { try { paint(await api('GET', '/api/h/servers/' + id + '/console')); } catch (e) { clearInterval(S.timer); } }, 3000);
  const cmd = $('input', { type: 'text', placeholder: 'Type a command, for example: say Restarting in 5 minutes', disabled: !v.running,
    'aria-label': 'Server command', style: 'font: 13px var(--mono)' });
  const send = async (e) => {
    e.preventDefault();
    if (!cmd.value.trim()) return;
    try { paint(await api('POST', '/api/h/servers/' + id + '/command', { text: cmd.value })); cmd.value = ''; log.scrollTop = log.scrollHeight; }
    catch (ex) { fail(ex); }
  };
  return [$('div', { class: 'two' },
    $('div', { class: 'card stack' },
      $('div', { class: 'row' }, pill(v.running), $('span', { class: 'grow mono small muted' }, v.address),
        v.running ? $('button', { class: 'btn', onclick: () => power(id, 'stop', v.name + ' is stopped.') }, 'Stop')
          : $('button', { class: 'btn blue', disabled: v.suspended, onclick: () => power(id, 'start', v.name + ' is started.') }, 'Start'),
        $('button', { class: 'btn', disabled: !v.running, onclick: () => power(id, 'restart', v.name + ' was restarted.') }, 'Restart')),
      log,
      $('form', { class: 'row', style: 'flex-wrap: nowrap', onsubmit: send }, $('div', { class: 'grow' }, cmd),
        $('button', { class: 'btn blue', type: 'submit', disabled: !v.running }, 'Send'))),
    $('div', { class: 'stack' }, $('div', { class: 'card stack' }, $('h2', {}, 'Right now'), meters),
      $('div', { class: 'card stack' }, title, people)))];
}

async function modsTab(v) {
  const id = v.id, base = '/api/h/servers/' + id;
  const game = (await api('GET', '/api/h/games')).games.find((g) => g.name === v.game) || { flavors: [v.flavor], versions: [v.version] };
  const chips = (label, list, cur, pick) => $('div', { class: 'tabs', role: 'group', 'aria-label': label, style: 'align-self: flex-start; flex-wrap: wrap' },
    list.map((x) => $('button', { 'aria-pressed': String(x === cur), onclick: () => x !== cur && pick(x) }, x)));
  const kind = $('div', { class: 'card stack' }, $('h2', {}, 'Kind and version'),
    chips('Kind of ' + v.game, game.flavors, v.flavor, (x) => act(() => api('POST', base + '/kind', { flavor: x, version: v.version }), 'Kind changed to ' + x + '. A backup was made first.')),
    chips('Version', game.versions, v.version, (x) => act(() => api('POST', base + '/kind', { flavor: v.flavor, version: x }), 'Version changed to ' + x + '. A backup was made first.')),
    $('p', { class: 'small muted' }, 'A backup is made before the kind or version changes.'));
  const pack = $('div', { class: 'card stack' }, $('h2', {}, 'Whole modpacks'),
    $('p', { class: 'small muted' }, 'Installing a modpack from a CurseForge or Modrinth link is not built yet. For now, add the mod files one by one or several at once.'));
  if (!v.has_mods) {
    return [$('div', { class: 'two' }, $('div', { class: 'card stack' }, $('h2', {}, 'No mods on a plain server'),
      $('p', { class: 'muted' }, 'Change the kind to Fabric or NeoForge to add mods.')), $('div', { class: 'stack' }, kind))];
  }
  const { mods } = await api('GET', base + '/mods');
  const picker = $('input', { type: 'file', multiple: true, accept: '.jar', hidden: true, onchange: () => act(async () => {
    for (const f of picker.files) await api('PUT', base + '/mods/upload?name=' + encodeURIComponent(f.name), f);
  }, picker.files.length === 1 ? 'Mod added.' : 'Mods added.') });
  return [$('div', { class: 'two' },
    $('div', { class: 'card stack' },
      $('div', { class: 'row', style: 'justify-content: space-between' }, $('h2', {}, mods.length + (mods.length === 1 ? ' mod' : ' mods')),
        $('button', { class: 'btn', onclick: () => picker.click() }, 'Add mod files'), picker),
      mods.length ? $('div', { class: 'scroll' }, $('table', {},
        $('thead', {}, $('tr', {}, $('th', {}, 'Mod file'), $('th', { class: 'num' }, 'Size'), $('th', { class: 'c' }, 'On'), $('th', {}, ''))),
        $('tbody', {}, mods.map((m) => {
          const box = $('input', { type: 'checkbox', checked: m.on, 'aria-label': m.name + ', on',
            onchange: () => act(() => api('POST', base + '/mods/toggle', { name: m.name, on: box.checked })) });
          return $('tr', {}, $('td', { class: 'name', style: m.on ? null : 'color: var(--soft)' }, m.name), $('td', { class: 'num muted' }, size(m.size)),
            $('td', { class: 'c' }, $('label', { style: 'display: inline-grid; place-items: center; width: 44px; height: 44px' }, box)),
            $('td', { class: 'num' }, $('button', { class: 'btn link', style: 'color: var(--warn)', 'aria-label': 'Remove ' + m.name,
              onclick: () => act(() => api('POST', base + '/mods/remove', { name: m.name }), m.name + ' removed.') }, 'Remove')));
        }))))
        : $('p', { class: 'muted' }, 'No mods yet. Add .jar files made for ' + v.flavor + ' ' + v.version + '.')),
    $('div', { class: 'stack' }, kind, pack))];
}

async function backupsTab(v) {
  const id = v.id, base = '/api/h/servers/' + id + '/backups';
  const { backups } = await api('GET', base);
  const keepLabel = $('b', { style: 'font: 600 22px var(--display)' }, v.keep + ' backups');
  const auto = $('input', { type: 'checkbox', checked: v.auto_backup, onchange: () => act(() => api('PUT', base + '/settings', { auto: auto.checked, keep: v.keep })) });
  const keep = $('input', { type: 'range', min: 3, max: 14, value: v.keep, 'aria-label': 'How many automatic backups to keep',
    oninput: () => { keepLabel.textContent = keep.value + ' backups'; },
    onchange: () => act(() => api('PUT', base + '/settings', { auto: v.auto_backup, keep: Number(keep.value) })) });
  return [$('div', { class: 'two' },
    $('div', { class: 'card stack' },
      $('div', { class: 'row', style: 'justify-content: space-between' }, $('h2', {}, backups.length + (backups.length === 1 ? ' backup' : ' backups')),
        $('button', { class: 'btn blue', onclick: () => act(() => api('POST', base), 'Backup made.') }, 'Back up now')),
      backups.length ? $('div', { class: 'scroll' }, $('table', {},
        $('thead', {}, $('tr', {}, $('th', {}, 'When'), $('th', {}, 'Kind'), $('th', { class: 'num' }, 'Size'), $('th', {}, ''))),
        $('tbody', {}, backups.map((b) => $('tr', {},
          $('td', { style: 'font-weight: 600; white-space: nowrap' }, when(b.at)), $('td', { class: 'muted' }, b.kind), $('td', { class: 'num muted' }, size(b.size)),
          $('td', { class: 'num', style: 'white-space: nowrap' },
            $('a', { class: 'btn link', style: 'display: inline-flex; align-items: center', href: base + '/' + b.id + '/download' }, 'Download'),
            twoStep('Restore', 'Yes, restore', () => act(() => api('POST', base + '/' + b.id + '/restore'),
              'Restored to ' + when(b.at) + '. The state from a moment ago was saved as a new backup.'), 'btn'),
            twoStep('Delete', 'Yes, delete', () => act(() => api('DELETE', base + '/' + b.id), 'Backup deleted.'), 'btn link')))))))
        : $('p', { class: 'muted' }, 'No backups yet.'),
      $('p', { class: 'small muted' }, 'Restoring puts the server back as it was then. The current state is backed up first, so you can undo it.')),
    $('div', { class: 'stack' },
      $('div', { class: 'card stack' }, $('h2', {}, 'Automatic backups'),
        $('label', { class: 'row', style: 'min-height: 44px; flex-wrap: nowrap' }, auto, $('span', {}, 'Every day, from 4:00 in the morning')),
        $('div', { class: 'row', style: 'justify-content: space-between' }, $('span', {}, 'Keep the last'), keepLabel), keep,
        $('p', { class: 'small muted' }, 'Older automatic backups are removed. Ones you make yourself stay until you delete them.')),
      $('div', { class: 'card stack' }, $('h2', {}, 'Delete this server'),
        $('p', { class: 'small muted' }, 'Removes the server, its world and all its backups for good.'),
        twoStep('Delete server', 'Yes, delete it for good', async () => {
          try { await api('DELETE', '/api/h/servers/' + id); S.sid = null; S.page = 'servers'; S.notice = { text: v.name + ' was deleted.' }; render(); }
          catch (ex) { fail(ex); }
        }))))];
}

// ---------- Owner: overview ----------
async function hOverview() {
  const o = await api('GET', '/api/h/overview');
  const m = o.memory;
  const stat = (label, big, sub) => $('div', { class: 'card stack', style: 'gap: 8px' }, $('span', { class: 'muted' }, label),
    $('span', { class: 'big' }, big), $('span', { class: 'small muted' }, sub));
  return [
    $('div', {}, $('h1', {}, o.running ? 'Everything is running' : 'No servers are running'),
      $('p', { class: 'muted' }, o.servers + (o.servers === 1 ? ' server' : ' servers') + ' and ' + o.customers + (o.customers === 1 ? ' customer' : ' customers') + ', on one machine.')),
    noticeBar(),
    $('div', { class: 'disks' },
      $('div', { class: 'hero' }, $('b', {}, 'Memory you can still sell'), $('span', { class: 'big' }, m.left + ' GB'),
        $('span', { class: 'small' }, m.sold + ' GB sold, ' + m.yours + ' GB for your own servers, ' + m.total + ' GB in all')),
      stat('In use right now', m.in_use + ' GB', 'by ' + o.running + ' running ' + (o.running === 1 ? 'server' : 'servers')),
      stat('Servers', String(o.servers), o.running + ' running'),
      stat('Customers', String(o.customers), 'Payment is not built yet')),
    $('div', { class: 'two' },
      $('div', { class: 'card stack' }, $('h2', {}, 'Busiest servers right now'),
        o.busy.length ? $('div', { class: 'scroll' }, $('table', {},
          $('thead', {}, $('tr', {}, $('th', {}, 'Server'), $('th', {}, 'Whose'), $('th', {}, 'Players'), $('th', {}, 'Memory'), $('th', {}, 'Processor'))),
          $('tbody', {}, o.busy.map((v) => $('tr', {},
            $('td', { class: 'name' }, $('button', { class: 'namelink', onclick: () => openServer(v.id) }, v.name), $('div', { class: 'small muted' }, v.game)),
            $('td', { class: 'muted' }, v.who), $('td', {}, v.players + ' of ' + v.max_players),
            $('td', { style: v.mem / v.size > 0.85 ? 'color: var(--warn)' : null }, v.mem + ' of ' + v.size + ' GB'),
            $('td', { style: v.cpu > 70 ? 'color: var(--warn)' : null }, v.cpu + '%'))))))
          : $('p', { class: 'muted' }, 'Nothing is running.')),
      $('div', { class: 'card stack' }, $('h2', {}, o.alerts.length ? 'Needs you' : 'All clear'),
        o.alerts.length ? o.alerts.map((a) => $('div', { style: 'background: var(--card2); border-radius: 14px; padding: 12px 14px' },
          $('b', { style: 'color: var(--warn)' }, a.title), $('div', { class: 'small muted' }, a.text)))
          : $('p', { class: 'muted' }, 'Nothing needs you right now.'))),
  ];
}

// ---------- Owner: customers ----------
async function hCustomers() {
  const { customers } = await api('GET', '/api/h/customers');
  const c = customers.find((x) => x.id === S.csel) || customers[0];
  const status = (x) => (x.suspended ? 'Suspended' : x.waiting ? 'Has not set a password yet' : 'Active');
  const name = $('input', { type: 'text', placeholder: 'Name for the new customer', 'aria-label': 'Name for the new customer' });
  const add = async (e) => {
    e.preventDefault();
    try {
      const r = await api('POST', '/api/users', { name: name.value, level: 'member', access: {}, away: true });
      S.csel = r.id; S.code = { name: name.value.trim(), code: r.code }; S.notice = null; render();
    } catch (ex) { fail(ex); }
  };
  const total = customers.reduce((a, x) => a + x.monthly, 0);
  return [
    $('div', {}, $('h1', {}, 'Customers'),
      $('p', { class: 'muted' }, customers.length + (customers.length === 1 ? ' customer, ' : ' customers, ') + money(total).toLowerCase() + '. Payment is not built yet, so nobody is charged.')),
    noticeBar(),
    S.code && $('div', { class: 'note stack', role: 'status' },
      $('p', {}, 'Give ' + S.code.name + ' this one-time code. On the sign-in page they choose "I have a one-time code" and set their own password.'),
      $('div', { class: 'code' }, S.code.code), $('p', { class: 'small muted' }, 'It works once, for 7 days, and is only shown now.')),
    $('div', { class: 'two' },
      $('div', { class: 'card stack' },
        customers.length ? $('div', { class: 'scroll' }, $('table', {},
          $('thead', {}, $('tr', {}, $('th', {}, 'Customer'), $('th', {}, 'Servers'), $('th', {}, 'Pays'), $('th', {}, 'Status'), $('th', {}, ''))),
          $('tbody', {}, customers.map((x) => $('tr', { style: c && x.id === c.id ? 'background: var(--blue-card)' : null },
            $('td', { class: 'name' }, $('b', {}, x.name), $('div', { class: 'small muted' }, 'Since ' + new Date(x.since * 1000).toLocaleDateString([], { month: 'short', day: 'numeric' }))),
            $('td', {}, String(x.servers.length)), $('td', {}, money(x.monthly)),
            $('td', { style: 'font-weight: 600; color: ' + (x.suspended ? 'var(--warn)' : x.waiting ? 'var(--muted)' : 'var(--accent)') }, status(x)),
            $('td', { class: 'num' }, $('button', { class: 'btn', 'aria-pressed': String(!!c && x.id === c.id), 'aria-label': 'View ' + x.name,
              onclick: () => { S.csel = x.id; S.code = null; S.notice = null; render(); } }, 'View')))))))
          : $('p', { class: 'muted' }, 'No customers yet. Add the first one below.'),
        $('form', { class: 'row', style: 'flex-wrap: nowrap', onsubmit: add }, $('div', { class: 'grow' }, name), $('button', { class: 'btn blue', type: 'submit' }, 'Add customer'))),
      c ? $('div', { class: 'card stack' },
        $('div', {}, $('h2', { style: 'font-size: 22px' }, c.name), $('span', { class: 'muted' }, status(c))),
        c.servers.length ? c.servers.map((v) => $('button', { class: 'pick', onclick: () => openServer(v.id) }, tile(v.game, v.tint),
          $('span', {}, $('b', {}, v.name), $('br'), $('span', { class: 'small muted' }, kindOf(v) + (v.running ? ', running' : ', stopped')))))
          : $('p', { class: 'muted' }, 'No servers yet.'),
        $('p', { class: 'small muted' }, c.suspended ? 'Their servers are stopped and cannot be started. Nothing is deleted.' : 'Suspending stops their servers and keeps them stopped. Nothing is deleted.'),
        $('div', { class: 'row' },
          c.suspended ? $('button', { class: 'btn blue', onclick: () => act(() => api('POST', '/api/h/customers/' + c.id + '/suspend', { on: false }), c.name + ' can start their servers again.') }, 'Resume ' + c.name)
            : twoStep('Suspend', 'Yes, suspend ' + c.name, () => act(() => api('POST', '/api/h/customers/' + c.id + '/suspend', { on: true }), c.name + ' is suspended.')),
          twoStep('Remove customer', 'Yes, remove them and their servers', () => act(async () => { await api('DELETE', '/api/users/' + c.id); S.csel = null; S.code = null; }, c.name + ' and their servers were removed.'), 'btn')))
        : $('div', {})),
  ];
}

// ---------- Owner: games ----------
async function hGames() {
  const { games } = await api('GET', '/api/h/games');
  const offered = games.filter((g) => g.offered).length;
  return [
    $('div', {}, $('h1', {}, 'Games'), $('p', { class: 'muted' }, offered + ' of ' + games.length + ' games offered to customers')),
    noticeBar(),
    $('div', { class: 'two' },
      $('div', { class: 'card scroll' }, $('table', {},
        $('thead', {}, $('tr', {}, $('th', {}, 'Game'), $('th', {}, 'Smallest size'), $('th', {}, 'Servers now'), $('th', { class: 'c' }, 'Offered'))),
        $('tbody', {}, games.map((g) => {
          const box = $('input', { type: 'checkbox', checked: g.offered, 'aria-label': 'Offer ' + g.name,
            onchange: () => act(() => api('PUT', '/api/h/games', { game: g.name, on: box.checked }),
              box.checked ? g.name + ' is offered again.' : g.name + ' is hidden from customers. Servers already made keep running.') });
          return $('tr', {}, $('td', {}, $('div', { class: 'row', style: 'flex-wrap: nowrap' }, tile(g.name, g.tint),
            $('div', {}, $('b', { style: g.offered ? null : 'color: var(--soft)' }, g.name), $('div', { class: 'small muted' }, g.kind)))),
            $('td', { class: 'muted' }, g.min_gb + ' GB'), $('td', {}, String(g.servers)),
            $('td', { class: 'c' }, $('label', { style: 'display: inline-grid; place-items: center; width: 44px; height: 44px' }, box)));
        })))),
      $('div', { class: 'card stack' }, $('h2', {}, 'Adding games'),
        $('p', { class: 'small muted' }, 'Every game is a recipe: its name, the least memory it needs, its port and how many players it takes. The 12 here come from the recipes file. Adding one from this page is not built yet.'))),
  ];
}
