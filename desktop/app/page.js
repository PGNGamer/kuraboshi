'use strict';
let S = null, page = null, shown = '', typed = { host: 'kuraboshi.local', name: '' }, error = '', busy = '', armed = '', command = '';
const MAC = () => S.pc === 'Mac';
const main = document.getElementById('main');

function h(tag, props, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k === 'class') e.className = v;
    else if (v === true) e.setAttribute(k, ''); else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const k of kids.flat(9)) if (k || k === 0) e.append(k);
  return e;
}
const btn = (text, fn, more) => h('button', { class: 'btn', onclick: fn, ...more }, text);
// Does something and says what went wrong, if anything. The page is drawn again from the app's answer.
async function ask(what, x, name) {
  busy = name || what; error = ''; draw(true);
  const r = await window.kura.ask(what, x);
  busy = ''; if (r.error) error = r.error;
  draw(true);
  return r;
}
// Asks once more before it happens
const sure = (key, text, again, fn) => btn(armed === key ? again : text, () => { if (armed !== key) { armed = key; draw(true); document.querySelector('[data-armed]').focus(); } else { armed = ''; fn(); } }, armed === key ? { 'data-armed': true } : {});
const wrong = () => error && h('p', { class: 'bad', role: 'alert' }, error);

function go(to) {
  page = S.connected ? to : 'connect';
  armed = error = '';
  window.kura.ask('show', page);
  draw(true);
  main.scrollTop = 0;
}

const pages = {
  connect() {
    const field = (key, text, type) => h('label', {}, text, h('input', { type: type || 'text', id: key, value: typed[key], required: true, autocomplete: 'off', spellcheck: 'false', oninput: (e) => { if (key !== 'password') typed[key] = e.target.value; } }));
    return h('div', { class: 'small' }, h('img', { src: 'icon.png', width: 64, height: 64, alt: '' }), h('h1', {}, 'Connect to Kuraboshi'),
      h('p', { class: 'quiet' }, 'Do this at home the first time, on the same network as the server. After that it works from anywhere.'),
      h('form', { class: 'small', onsubmit: async (e) => {
        e.preventDefault();
        const password = document.getElementById('password').value, b = e.target.querySelector('button'), say = e.target.querySelector('.bad');
        b.disabled = true; b.textContent = 'Connecting'; say.hidden = true;
        const r = await window.kura.ask('connect', { ...typed, password });
        b.disabled = false; b.textContent = 'Connect';
        if (r.error) { say.textContent = r.error; say.hidden = false; }
      } }, field('host', 'Server address'), field('name', 'Your name'), field('password', 'Password', 'password'), h('p', { class: 'bad', role: 'alert', hidden: true }), h('div', {}, h('button', { class: 'btn main' }, 'Connect'))),
      h('p', { class: 'quiet fine' }, 'Your password isn\'t kept on this ' + S.pc + '. The server gives this ' + S.pc + ' its own key, which you can remove at any time.'));
  },
  drives() {
    const good = S.link === 'home' || S.link === 'away';
    const trouble = { offline: S.away.ip ? 'The server doesn\'t answer, at home or through Tailscale. It is tried again every few seconds.' : 'The server doesn\'t answer. If you\'re away from home, set up "Away from home" the next time you\'re there.',
      wrong: 'Another server answered instead of yours, so nothing was sent to it. If you reinstalled Kuraboshi, disconnect this ' + S.pc + ' and connect it again.',
      removed: 'This ' + S.pc + ' was removed on the server, or your account changed. Connect it again to go on.', homeonly: 'Your account can only be used at home. The owner can change that under Users.' }[S.link] || (good && S.problem);
    const again = S.link === 'wrong' || S.link === 'removed';
    return h('div', {}, h('h1', {}, 'Network drives'), h('p', { class: 'quiet lead' }, 'They are folders in ' + S.folder + (MAC() ? ' and in the Finder\'s sidebar' : '') + ', and every program can use them.'),
      trouble && h('section', { class: 'card blue', role: 'status' }, h('p', { class: 'bad' }, trouble), again ? sure('leave', 'Disconnect this ' + S.pc, 'Yes, disconnect it', () => ask('leave')) : S.link === 'offline' && btn(busy === 'again' ? 'Trying' : 'Try again now', () => ask('again'), { disabled: busy === 'again' })),
      good && S.needsSetup && h('section', { class: 'card blue' }, h('h2', {}, 'One step to turn on network drives'),
        h('p', { class: 'quiet' }, 'Linux lets only an administrator connect drives. Set this up once, and Linux asks for your password. After that the drives connect by themselves.'),
        wrong(), command && [h('p', { class: 'quiet' }, 'You can also do it in a terminal. Paste this there, then press Look again:'), h('code', {}, command)],
        h('div', { class: 'row' }, btn(S.setup ? 'Setting up' : 'Set up network drives', async () => { const r = await ask('setup'); if (r.error) { command = (await window.kura.ask('saveSetup')).result; draw(true); } }, { class: 'btn main', disabled: S.setup }), command && btn('Look again', () => ask('again')))),
      !S.needsSetup && wrong(),
      S.list.map((d) => h('section', { class: 'card drive', 'aria-label': d.name },
        h('div', {}, h('h2', {}, d.name), h('p', { class: 'quiet fine' }, (d.edit ? 'View and edit' : 'View only') + ', ' + (busy === 'd-' + d.key ? 'working on it' : d.connected ? 'connected' : d.on ? 'not connected' : 'turned off')), d.problem && h('p', { class: 'bad fine' }, d.problem)),
        btn('Open', () => ask('openDrive', d.key), { disabled: !d.connected, 'aria-label': 'Open ' + d.name }),
        h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: d.on, disabled: S.needsSetup || busy === 'd-' + d.key, 'aria-label': 'Connect ' + d.name, onchange: (e) => ask('choose', { key: d.key, on: e.target.checked }, 'd-' + d.key) })))),
      good && S.drivesSeen && !S.list.length && h('p', { class: 'quiet' }, 'Your account can\'t open any drives yet. Ask the owner to give you access.'),
      S.list.length > 0 && h('p', { class: 'quiet fine' }, 'What you delete here goes to Kuraboshi\'s trash bin, so you can restore it from the server panel. Saving over a file doesn\'t keep the old one.'));
  },
  panel() {
    const p = S.panel;
    return h('div', { class: 'mid', role: 'status' }, p && [h('h2', {}, p.title), p.text && h('p', { class: 'quiet' }, p.text), p.out && h('div', {}, btn('Open in the browser', () => window.kura.ask('browser')))]);
  },
  away() {
    const a = S.away, t = a.tailscale;
    return h('div', {}, h('h1', {}, 'Away from home'), h('p', { class: 'quiet lead' }, 'A private, encrypted connection to your server through Tailscale. No port is opened on your router. The drives and the server panel then work the same from anywhere.'),
      h('section', { class: 'card' }, h('h2', {}, '1. On the server: ' + (a.ip ? 'ready' : 'not set up yet')), h('p', { class: 'quiet' }, !a.ip ? 'The owner opens the server panel, chooses Devices, then Turn on away from home, and signs in to Tailscale once.' : a.allowed ? 'The server is on Tailscale as ' + (a.name || a.ip) + '.' : 'The server is on Tailscale, but your account is only allowed at home. The owner can change that under Users.'), !a.ip && btn('Open the server panel', () => go('panel'))),
      h('section', { class: 'card' }, h('h2', {}, '2. On this ' + S.pc + ': ' + ({ on: 'ready', missing: 'Tailscale isn\'t installed', off: 'Tailscale is turned off', signedout: 'sign in to Tailscale' }[t] || 'looking')),
        t === 'on' ? h('p', { class: 'quiet' }, 'Tailscale is running. Leave it on when you go out.') : t === 'missing' ? h('p', { class: 'quiet' }, 'Install Tailscale and sign in with the same account as the server. Then come back to this page.')
          : t && MAC() ? h('p', { class: 'quiet' }, 'Press the button, then sign in from the Tailscale icon in the menu bar, with the same account as the server.') : [h('p', { class: 'quiet' }, 'Sign in with the same account as the server. If the button does nothing, type this in a terminal:'), h('code', {}, 'sudo systemctl enable --now tailscaled && sudo tailscale up')],
        h('div', { class: 'row' }, t && t !== 'on' && btn(t === 'missing' ? 'Get Tailscale' : busy === 'tailscale' ? 'Opening' : 'Turn on Tailscale', () => ask('tailscale'), { disabled: busy === 'tailscale' }), t && btn('Look again', () => window.kura.ask('show', 'away')))),
      h('section', { class: 'card' }, h('h2', {}, '3. Try it'), h('p', { class: 'quiet', role: 'status' }, a.test || 'Checks the way in from outside. You can do this at home too.'), btn('Check the connection', () => ask('test'), { disabled: !a.ip || busy === 'test' })));
  },
  settings() {
    const u = S.update;
    return h('div', {}, h('h1', {}, 'Settings'), wrong(),
      h('section', { class: 'card' }, h('h2', {}, 'This ' + S.pc), h('p', { class: 'quiet' }, 'Signed in as ' + S.account.user + ' on ' + S.account.host + '. This ' + S.pc + ' is called ' + S.account.device + '.'),
        h('label', { class: 'switch' }, h('input', { type: 'checkbox', checked: S.starts, onchange: (e) => ask('starts', e.target.checked) }), 'Start when you sign in to ' + (MAC() ? 'your Mac' : 'Linux') + ', so the drives are there')),
      h('section', { class: 'card' }, h('h2', {}, 'App updates'), h('p', { class: 'quiet', role: 'status' }, u.text), btn(u.ready ? 'Install version ' + u.ready : 'Look for a new version', () => window.kura.ask(u.ready ? 'install' : 'look'), { disabled: u.busy })),
      h('section', { class: 'card' }, h('h2', {}, 'Disconnect this ' + S.pc), h('p', { class: 'quiet' }, 'Removes the network drives and this ' + S.pc + '\'s key. Nothing on the server is deleted.'), sure('leave', 'Disconnect this ' + S.pc, 'Yes, disconnect it', () => ask('leave'))),
      !MAC() && !S.needsSetup && h('section', { class: 'card' }, h('h2', {}, 'Remove the drive service'), h('p', { class: 'quiet' }, 'Takes the drives off this PC and removes the part that an administrator set up. Do this before you delete the app.'), sure('service', 'Remove it', 'Yes, remove it', () => ask('removeService'))));
  },
};

function draw(force) {
  if (!S) return;
  const now = JSON.stringify([S, page, busy, error, armed, command]);
  if (!force && now === shown) return;
  if (page === 'connect' && shown && !force) { shown = now; return; }       // don't take away what is being typed
  shown = now;
  document.getElementById('top').hidden = page === 'connect';
  for (const b of document.querySelectorAll('nav button')) if (b.dataset.page === page) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  const link = document.getElementById('link');
  link.className = S.link === 'home' || S.link === 'away' ? 'good' : S.link === 'looking' ? 'soft' : '';
  link.lastElementChild.textContent = S.words;
  const spot = document.activeElement && main.contains(document.activeElement) ? [...main.querySelectorAll('button,input')].indexOf(document.activeElement) : -1;
  main.replaceChildren(pages[page]());
  if (spot >= 0) { const e = main.querySelectorAll('button,input')[spot]; if (e) e.focus(); }
  if (page === 'connect') { const e = document.getElementById(typed.name ? 'password' : 'name'); if (e) e.focus(); }
}

window.kura.onState((s) => {
  const was = S; S = s;
  if (!S.needsSetup) command = '';
  if (!was || was.connected !== S.connected) go('drives'); else draw();
});
window.kura.onGo((to) => { if (S) go(to); });
for (const b of document.querySelectorAll('nav button')) b.addEventListener('click', () => go(b.dataset.page));
window.kura.ask('ready');
