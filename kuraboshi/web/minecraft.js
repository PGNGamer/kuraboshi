// Minecraft and Plex pages. Uses the helpers from app.js and hosting.js.
'use strict';

const mcAddress = (v) => location.hostname + (v.port === 25565 ? '' : ':' + v.port);
const mcState = (v) => $('span', { class: 'pill' + (v.state === 'running' ? ' on' : '') + (v.state === 'failed' ? ' bad' : '') },
  { running: 'Running', starting: 'Starting', failed: 'Stopped by a problem', stopped: 'Stopped' }[v.state]);
const pick = (label, list, value, change) => $('label', { class: 'field' }, $('span', {}, label),
  $('select', { 'aria-label': label, onchange: (e) => change(e.target.value) }, list.map((x) => {
    const [v, text] = Array.isArray(x) ? x : [x, x];
    return $('option', { value: v, selected: v === value }, text);
  })));
const mcButtons = (v) => [
  v.running ? twoStep('Stop', 'Yes, stop it', () => power(v.id, 'stop', v.name + ' is saved and stopped.'), 'btn')
    : $('button', { class: 'btn blue', onclick: () => power(v.id, 'start', v.name + ' is starting.') }, 'Start'),
  $('button', { class: 'btn', disabled: !v.running, onclick: () => power(v.id, 'restart', v.name + ' is starting again.') }, 'Restart')];

async function mcServers() {
  const { servers } = await api('GET', '/api/h/servers');
  if (servers.some((v) => v.state === 'starting')) S.timer = setInterval(async () => {
    try { const now = (await api('GET', '/api/h/servers')).servers; if (now.some((v, i) => !servers[i] || v.state !== servers[i].state)) render(); } catch (e) { /* next time */ }
  }, 4000);
  return [
    $('div', { class: 'row' }, $('div', { class: 'grow' }, $('h1', {}, 'Minecraft'),
      $('p', { class: 'muted' }, 'Your own servers, for Java Edition. Worlds live on the storage and are backed up every day.')),
      $('button', { class: 'btn blue', onclick: () => go('mcnew') }, 'New server')),
    noticeBar(),
    servers.length ? $('div', { class: 'servers' }, servers.map((v) => $('div', { class: 'card stack' },
      $('div', { class: 'row', style: 'flex-wrap: nowrap' }, tile('Minecraft', v.tint), $('div', { class: 'grow' },
        $('button', { class: 'namelink', style: 'padding: 0; font: 600 18px var(--display)', onclick: () => mcOpen(v.id) }, v.name),
        $('div', { class: 'small muted' }, v.flavor + ' ' + v.version + ', ' + v.size + ' GB' + (S.state.me.name !== v.who ? ', ' + v.who + "'s" : ''))), mcState(v)),
      $('div', { class: 'addr', style: 'min-height: 40px; align-items: center' }, mcAddress(v)),
      meter('Players', v.state === 'running' ? v.players + ' of ' + v.max_players + ' online' : '-', v.max_players ? v.players / v.max_players : 0),
      meter('Memory', v.running ? v.mem + ' of ' + v.size + ' GB' : '-', v.mem / v.size),
      $('div', { class: 'row' }, mcButtons(v), $('button', { class: 'btn', style: 'margin-left: auto', onclick: () => mcOpen(v.id) }, 'Open')))))
      : $('div', { class: 'card stack' }, $('h2', {}, 'No servers yet'), $('p', { class: 'muted' }, 'Make one with New server. It takes a few minutes the first time, because Java and the game are downloaded.')),
    $('p', { class: 'small muted' }, 'People on your network, or on your Tailscale, join with the address shown. For anyone else, forward the port on your router to this server.')];
}
function mcOpen(id, tab) { S.sid = id; S.stab = tab || 'console'; go('mcserver'); }

async function mcNew() {
  const { games, sizes, left } = await api('GET', '/api/h/games');
  const by = games[0].by_flavor, kinds = games[0].flavors;
  const f = { flavor: kinds[0], version: by[kinds[0]][0], name: '', size: (sizes.filter((z) => z.gb <= left && z.gb <= 4).pop() || {}).gb };
  const form = $('form', { class: 'card stack', style: 'max-width: 620px', onsubmit: async (e) => {
    e.preventDefault();
    const b = form.querySelector('button[type=submit]');
    b.disabled = true; b.textContent = 'Making it';
    try {
      const v = await api('POST', '/api/h/servers', { ...f, game: 'Minecraft', eula: eula.checked });
      S.sid = v.id; S.stab = 'console'; S.page = 'mcserver'; S.notice = { text: v.name + ' is being set up. Follow along below.' }; render();
    } catch (ex) { b.disabled = false; b.textContent = 'Make the server'; err.hidden = false; err.textContent = ex.message; }
  } });
  const eula = $('input', { type: 'checkbox', required: true });
  const err = $('p', { class: 'error', role: 'alert', hidden: true });
  const draw = () => {
    const name = $('input', { type: 'text', required: true, maxLength: 40, value: f.name, oninput: () => { f.name = name.value; } });
    if (!by[f.flavor].includes(f.version)) f.version = by[f.flavor][0];
    form.replaceChildren(
      $('label', { class: 'field' }, $('span', {}, 'Name'), name),
      pick('Kind', kinds.map((k) => [k, { Plain: 'Plain, without mods', Fabric: 'Fabric, for Fabric mods', NeoForge: 'NeoForge, for NeoForge mods' }[k]]), f.flavor, (x) => { f.flavor = x; draw(); }),
      pick('Version', by[f.flavor], f.version, (x) => { f.version = x; }),
      sizes.some((z) => z.gb <= left) ? pick('Memory', sizes.filter((z) => z.gb <= left).map((z) => [String(z.gb), z.gb + ' GB: ' + z.fit.toLowerCase()]), String(f.size), (x) => { f.size = Number(x); })
        : $('p', { class: 'error' }, 'All the memory is taken by other servers.'),
      $('p', { class: 'small muted' }, left + ' GB can still be given to servers.'),
      $('label', { class: 'row', style: 'min-height: 44px; flex-wrap: nowrap' }, eula, $('span', {}, 'I accept the ', $('a', { href: 'https://aka.ms/MinecraftEULA', target: '_blank', rel: 'noopener' }, 'Minecraft EULA'))),
      err, $('button', { class: 'btn blue', type: 'submit', style: 'align-self: flex-start' }, 'Make the server'));
  };
  draw();
  return [$('button', { class: 'btn link', style: 'align-self: flex-start', onclick: () => go('servers') }, 'Back to Minecraft'), $('h1', {}, 'New Minecraft server'), noticeBar(), form];
}

async function mcServer() {
  if (!S.sid) { S.page = 'servers'; return mcServers(); }
  const v = await api('GET', '/api/h/servers/' + S.sid);
  const tabs = [['console', 'Console'], ['settings', 'Settings'], ['mods', 'Mods'], ['backups', 'Backups']];
  if (!tabs.some((t) => t[0] === S.stab)) S.stab = 'console';
  const body = await { console: mcConsole, settings: mcSettings, mods: mcMods, backups: mcBackups }[S.stab](v);
  return [
    $('button', { class: 'btn link', style: 'align-self: flex-start', onclick: () => go('servers') }, 'Back to Minecraft'),
    $('div', { class: 'row' }, tile('Minecraft', v.tint), $('div', { class: 'grow' }, $('h1', { style: 'font-size: 28px' }, v.name),
      $('span', { class: 'muted' }, v.flavor + ' ' + v.version + ', ' + v.size + ' GB')),
      $('div', { class: 'tabs', role: 'group', 'aria-label': 'This server' }, tabs.map(([k, label]) =>
        $('button', { 'aria-pressed': String(S.stab === k), onclick: () => { S.stab = k; S.notice = null; render(); } }, label)))),
    noticeBar(),
    v.restart_needed && $('div', { class: 'practice row', role: 'status' }, $('span', { class: 'grow' }, 'Changes are waiting. They take effect when the server restarts.'),
      $('button', { class: 'btn blue', onclick: () => power(v.id, 'restart', v.name + ' is starting again with your changes.') }, 'Restart to apply')),
    ...body];
}

async function mcConsole(v) {
  const base = '/api/h/servers/' + v.id;
  const log = $('div', { class: 'log', role: 'log', 'aria-label': 'Server messages' });
  const meters = $('div', { class: 'stack' }), people = $('div', { class: 'stack', style: 'gap: 6px' }), title = $('h2', {}, 'Players');
  let last = v.state;
  const paint = (c) => {
    if (c.state !== last) { last = c.state; render(); return; }
    const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.textContent = c.lines.join('\n') || 'Nothing yet.';
    if (atEnd) log.scrollTop = log.scrollHeight;
    meters.replaceChildren(meter('Memory', c.running ? c.usage.mem + ' of ' + v.size + ' GB' : 'Stopped', c.usage.mem / v.size), meter('Processor', c.running ? c.usage.cpu + '%' : 'Stopped', c.usage.cpu / 100));
    title.textContent = c.online ? c.online + (c.online === 1 ? ' player online' : ' players online') : 'Players';
    people.replaceChildren(...(c.players.length ? c.players.map((n) => $('div', { class: 'row' }, $('span', { class: 'grow' }, n),
      $('button', { class: 'btn link', style: 'color: var(--warn)', 'aria-label': 'Kick ' + n, onclick: async () => { try { paint(await api('POST', base + '/kick', { name: n })); } catch (ex) { fail(ex); } } }, 'Kick')))
      : [$('p', { class: 'muted' }, c.state === 'running' ? 'Nobody is online.' : 'The server isn\'t running.')]));
  };
  paint(await api('GET', base + '/console'));
  S.timer = setInterval(async () => { try { paint(await api('GET', base + '/console')); } catch (e) { /* next time */ } }, 3000);
  setTimeout(() => { log.scrollTop = log.scrollHeight; });
  const up = v.state === 'running';
  const cmd = $('input', { type: 'text', placeholder: 'Type a command, for example: say Hello', disabled: !up, 'aria-label': 'Server command', style: 'font: 13px var(--mono)' });
  const who = $('input', { type: 'text', placeholder: 'Minecraft name', disabled: !up, maxLength: 16, 'aria-label': 'Minecraft name' });
  const let_in = (action, text) => async () => {
    try { await api('POST', base + '/players', { name: who.value.trim(), action }); S.notice = { text: who.value.trim() + text }; render(); } catch (ex) { fail(ex); }
  };
  return [$('div', { class: 'two' },
    $('div', { class: 'card stack' }, $('div', { class: 'row' }, mcState(v), $('span', { class: 'grow mono small muted', style: 'min-width: 130px' }, mcAddress(v)), $('div', { class: 'row' }, mcButtons(v))), log,
      $('form', { class: 'row', style: 'flex-wrap: nowrap', onsubmit: async (e) => {
        e.preventDefault();
        if (!cmd.value.trim()) return;
        try { paint(await api('POST', base + '/command', { text: cmd.value })); cmd.value = ''; } catch (ex) { fail(ex); }
      } }, $('div', { class: 'grow' }, cmd), $('button', { class: 'btn blue', type: 'submit', disabled: !up }, 'Send'))),
    $('div', { class: 'stack' },
      $('div', { class: 'card stack' }, $('h2', {}, 'Let someone in'), $('p', { class: 'small muted' }, 'Only players on the list can join. Add yourself first. An operator can use every command in the game.'), who,
        $('div', { class: 'row' }, $('button', { class: 'btn blue', disabled: !up, onclick: let_in('allow', ' can join now.') }, 'Let in'),
          $('button', { class: 'btn', disabled: !up, onclick: let_in('op', ' is an operator now.') }, 'Make operator'),
          $('button', { class: 'btn link', disabled: !up, onclick: let_in('remove', ' can\'t join any more.') }, 'Take off the list')),
        !up && $('p', { class: 'small muted' }, 'This works once the server is running.')),
      $('div', { class: 'card stack' }, title, people), $('div', { class: 'card stack' }, $('h2', {}, 'Right now'), meters)))];
}

async function mcSettings(v) {
  const base = '/api/h/servers/' + v.id;
  const p = await api('GET', base + '/settings');
  const { games } = await api('GET', '/api/h/games');
  const by = games[0].by_flavor;
  const text = (key, label, extra) => { const i = $('input', { type: 'text', value: p[key], oninput: () => { p[key] = i.value; }, ...extra }); return $('label', { class: 'field' }, $('span', {}, label), i); };
  const kind = { flavor: v.flavor, version: v.version };
  const kindBox = $('div', { class: 'stack' });
  const drawKind = () => {
    if (!by[kind.flavor].includes(kind.version)) kind.version = by[kind.flavor][0];
    kindBox.replaceChildren(pick('Kind', games[0].flavors, kind.flavor, (x) => { kind.flavor = x; drawKind(); }), pick('Version', by[kind.flavor], kind.version, (x) => { kind.version = x; }));
  };
  drawKind();
  return [$('div', { class: 'two' },
    $('div', { class: 'card stack' }, $('h2', {}, 'Game settings'), text('motd', 'Text in the server list', { maxLength: 59 }), text('max-players', 'Most players at once', { inputMode: 'numeric' }),
      pick('Difficulty', ['peaceful', 'easy', 'normal', 'hard'], p.difficulty, (x) => { p.difficulty = x; }), pick('Game mode for new players', ['survival', 'creative', 'adventure'], p.gamemode, (x) => { p.gamemode = x; }),
      text('view-distance', 'How far players see, in chunks (4 to 24)', { inputMode: 'numeric' }),
      pick('Who can join', [['true', 'Only players you let in'], ['false', 'Anyone who can reach the server']], p['white-list'], (x) => { p['white-list'] = x; }),
      $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: () => act(() => api('PUT', base + '/settings', p), 'Saved.') }, 'Save')),
    $('div', { class: 'stack' }, $('div', { class: 'card stack' }, $('h2', {}, 'Kind and version'), kindBox,
      $('p', { class: 'small muted' }, 'A backup is made first. Going to an older version can damage a world, and mods must fit the kind and version.'),
      twoStep('Change', 'Yes, change it', () => act(() => api('POST', base + '/kind', kind), 'Changed. A backup was made first.'), 'btn')),
    $('div', { class: 'card stack' }, $('h2', {}, 'Delete this server'), $('p', { class: 'small muted' }, 'Removes the server, its world and its backups for good.'),
      twoStep('Delete server', 'Yes, delete it for good', async () => {
        try { await api('DELETE', base); S.sid = null; S.page = 'servers'; S.notice = { text: v.name + ' was deleted.' }; render(); } catch (ex) { fail(ex); }
      }))))];
}

async function mcMods(v) {
  const base = '/api/h/servers/' + v.id;
  if (!v.has_mods) return [$('div', { class: 'card stack' }, $('h2', {}, 'No mods on a plain server'), $('p', { class: 'muted' }, 'Change the kind to Fabric or NeoForge in Settings to add mods.'))];
  const { mods } = await api('GET', base + '/mods');
  const picker = $('input', { type: 'file', multiple: true, accept: '.jar', hidden: true, onchange: () => act(async () => {
    for (const f of picker.files) await api('PUT', base + '/mods/upload?name=' + encodeURIComponent(f.name), f);
  }, picker.files.length === 1 ? 'Mod added.' : 'Mods added.') });
  return [$('div', { class: 'card stack' },
    $('div', { class: 'row', style: 'justify-content: space-between' }, $('h2', {}, mods.length + (mods.length === 1 ? ' mod' : ' mods')), $('button', { class: 'btn blue', onclick: () => picker.click() }, 'Add mod files'), picker),
    mods.length ? $('div', { class: 'scroll' }, $('table', {}, $('thead', {}, $('tr', {}, $('th', {}, 'Mod file'), $('th', { class: 'num' }, 'Size'), $('th', { class: 'c' }, 'On'), $('th', {}, ''))),
      $('tbody', {}, mods.map((m) => {
        const box = $('input', { type: 'checkbox', checked: m.on, 'aria-label': m.name + ', on', onchange: () => act(() => api('POST', base + '/mods/toggle', { name: m.name, on: box.checked })) });
        return $('tr', {}, $('td', { class: 'name' }, m.name), $('td', { class: 'num muted' }, size(m.size)), $('td', { class: 'c' }, box),
          $('td', { class: 'num' }, $('button', { class: 'btn link', style: 'color: var(--warn)', 'aria-label': 'Remove ' + m.name, onclick: () => act(() => api('POST', base + '/mods/remove', { name: m.name }), m.name + ' removed.') }, 'Remove')));
      })))) : $('p', { class: 'muted' }, 'No mods yet.'),
    $('p', { class: 'small muted' }, 'Add .jar files made for ' + v.flavor + ' ' + v.version + '. ' + (v.flavor === 'Fabric' ? 'Most need Fabric API as well. ' : '') + 'Mods are programs, so only use ones you trust. They can see this server\'s own folder and nothing else of yours.'))];
}

async function mcBackups(v) {
  const base = '/api/h/servers/' + v.id + '/backups';
  const { backups } = await api('GET', base);
  const auto = $('input', { type: 'checkbox', checked: v.auto_backup, onchange: () => act(() => api('PUT', base + '/settings', { auto: auto.checked, keep: v.keep })) });
  const picker = $('input', { type: 'file', accept: '.zip', hidden: true, onchange: () => act(() => api('PUT', base + '/upload', picker.files[0]), 'Uploaded. Choose Restore beside it to use it.') });
  const now = $('button', { class: 'btn blue', onclick: () => { now.disabled = true; now.textContent = 'Backing up'; act(() => api('POST', base), 'Backup made.'); } }, 'Back up now');
  return [$('div', { class: 'card stack' },
    $('div', { class: 'row' }, $('h2', { class: 'grow' }, backups.length + (backups.length === 1 ? ' backup' : ' backups')), $('button', { class: 'btn', onclick: () => picker.click() }, 'Upload a world'), picker, now),
    backups.length ? $('div', { class: 'scroll' }, $('table', {}, $('thead', {}, $('tr', {}, $('th', {}, 'When'), $('th', {}, 'Kind'), $('th', { class: 'num' }, 'Size'), $('th', {}, ''))),
      $('tbody', {}, backups.map((b) => { const at = base + '/' + encodeURIComponent(b.id); return $('tr', {}, $('td', { style: 'font-weight: 600' }, when(b.at)), $('td', { class: 'muted' }, b.kind), $('td', { class: 'num muted' }, size(b.size)),
        $('td', { class: 'num' }, $('a', { class: 'btn link', style: 'display: inline-flex; align-items: center', href: at + '/download' }, 'Download'),
          twoStep('Restore', 'Yes, restore', () => act(() => api('POST', at + '/restore'), 'Restored. How it was a moment ago is saved as a new backup.'), 'btn'),
          twoStep('Delete', 'Yes, delete', () => act(() => api('DELETE', at), 'Backup deleted.'), 'btn link'))); })))) : $('p', { class: 'muted' }, 'No backups yet.'),
    $('label', { class: 'row', style: 'min-height: 44px; flex-wrap: nowrap' }, auto, $('span', {}, 'Back up every day from 4:00 in the morning, and keep the last ' + v.keep)),
    $('p', { class: 'small muted' }, 'Backups are zip files in the Game servers drive, under Minecraft backups. To bring a world from another PC, zip its folder and upload it here.'))];
}

// ---------- Plex ----------
async function plexPage() {
  const { plex } = await api('GET', '/api/remote');
  const set = (action, text) => async () => { try { await api('POST', '/api/remote', { action }); S.notice = text ? { text } : null; render(); } catch (ex) { fail(ex); } };
  const waiting = plex.state === 'installing' || (plex.state === 'on' && !plex.ready);
  if (waiting) S.timer = setInterval(async () => { try { const now = (await api('GET', '/api/remote')).plex; if (JSON.stringify(now) !== JSON.stringify(plex)) render(); } catch (e) { /* next time */ } }, 4000);
  const code = $('input', { type: 'text', placeholder: 'claim-', autocomplete: 'off', 'aria-label': 'Claim code', required: true });
  return [
    $('div', {}, $('h1', {}, 'Plex'), $('p', { class: 'muted' }, 'Watch the films and shows in your Plex drive on your TV, phone or browser.')), noticeBar(),
    $('div', { class: 'card stack', style: 'max-width: 680px' },
      plex.state === 'failed' && $('p', { class: 'error', role: 'alert' }, 'It didn\'t work: ' + plex.error),
      waiting ? $('p', { role: 'status', class: 'muted' }, plex.state === 'installing' ? 'Installing Plex. This can take a few minutes.' : 'Plex is starting.')
        : plex.state !== 'on' ? [$('p', {}, 'Plex isn\'t on. It is downloaded from Plex\'s own site, and its terms apply when you sign in.'), $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: set('plex-on') }, 'Turn on Plex')]
          : [
            !plex.claimed && $('form', { class: 'stack', onsubmit: async (e) => { e.preventDefault(); try { await api('POST', '/api/plex/claim', { text: code.value }); S.notice = { text: 'Plex is connected to your account.' }; render(); } catch (ex) { fail(ex); } } },
              $('h2', {}, 'Connect it to your Plex account'), $('p', {}, 'Open ', $('a', { href: 'https://www.plex.tv/claim', target: '_blank', rel: 'noopener' }, 'plex.tv/claim'), ', sign in, and paste the code here within 4 minutes.'),
              code, $('button', { class: 'btn blue', type: 'submit', style: 'align-self: flex-start' }, 'Connect')),
            plex.claimed && [$('h2', {}, 'Plex is on'), $('a', { class: 'btn blue', style: 'align-self: flex-start; display: inline-flex; align-items: center; text-decoration: none', href: 'https://app.plex.tv/desktop', target: '_blank', rel: 'noopener' }, 'Open Plex')],
            $('h2', {}, 'Add your films and shows'), $('p', { class: 'muted' }, 'Put them in the Plex drive, in folders such as Films and Shows. In Plex, add a library and choose the folder ', $('b', { class: 'mono' }, '/media/plex'), '. Plex can look at this drive but never change or delete anything in it.'),
            $('div', { class: 'row' }, $('button', { class: 'btn', onclick: set('plex-off', 'Plex is off. Its library is kept.') }, 'Turn off'), $('span', { class: 'small muted' }, 'Version ' + (plex.version || '').split('-')[0]))])];
}
