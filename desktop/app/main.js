// Kuraboshi for Linux and Mac: the window, the icon beside the clock, and what the page may ask for.
'use strict';
const { app, BrowserWindow, WebContentsView, Tray, Menu, Notification, ipcMain, shell, session, nativeImage, powerMonitor } = require('electron');
const fs = require('fs');
const path = require('path');
const { createHash } = require('crypto');
const { Store, MAC, PC, DATA, write, note, home } = require('./store');
const { Engine } = require('./engine');
const { Server, NoAnswer, WrongServer } = require('./server');
const drives = require('./drives');
const tailscale = require('./tailscale');
const updater = require('./updater');

app.setName('Kuraboshi');
if (MAC) app.commandLine.appendSwitch('use-mock-keychain');       // nothing of ours is kept in the keychain, so never ask about it
else app.setDesktopName('kuraboshi.desktop');
app.setPath('userData', path.join(DATA, 'window'));
process.on('unhandledRejection', note);
process.on('uncaughtException', note);
const INSTALLED = MAC ? path.resolve(process.execPath, '../../..') : path.join(DATA, 'Kuraboshi.AppImage');
const AUTOSTART = MAC ? path.join(home, 'Library/LaunchAgents/com.kuraboshi.app.plist') : path.join(process.env.XDG_CONFIG_HOME || path.join(home, '.config'), 'autostart/kuraboshi.desktop');
const ICON = path.join(__dirname, 'icon.png');
let store, engine, win, panel, tray, quitting = false, hiddenTip = false;

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => open());
  app.whenReady().then(begin).catch((e) => { note(e); app.exit(1); });
}

async function begin() {
  store = new Store();
  engine = new Engine(store);
  if (MAC && !app.isInApplicationsFolder() && app.isPackaged) {
    // A downloaded app runs from a place of macOS's own until it is moved, and can't update there.
    try { if (app.moveToApplicationsFolder({ conflictHandler: () => true })) return; } catch (e) { note(e); }
  }
  // Without this menu, copy and paste don't work on a Mac.
  Menu.setApplicationMenu(MAC ? Menu.buildFromTemplate([{ role: 'appMenu' }, { role: 'editMenu' }, { role: 'windowMenu' }]) : null);
  app.on('activate', () => open());
  settleIn();
  makeWindow();
  makeTray();
  engine.on('changed', () => { if (win.isDestroyed()) return; tell(); trayMenu(); followPanel(); });
  powerMonitor.on('resume', () => engine.refresh(true));
  if (!process.argv.includes('--tray') || !store.connected) open(); else if (MAC) app.dock.hide();
  engine.start();
  setInterval(() => look(true), 24 * 3600e3);
  setTimeout(() => look(true), 60e3);
}

// ---------- the window ----------
function makeWindow() {
  win = new BrowserWindow({ width: 1180, height: 800, minWidth: 720, minHeight: 520, show: false, backgroundColor: '#121316', title: 'Kuraboshi', icon: ICON,
    webPreferences: { preload: path.join(__dirname, 'preload.js'), sandbox: true, contextIsolation: true } });
  win.loadFile(path.join(__dirname, 'page.html'));
  win.webContents.on('will-navigate', (e) => e.preventDefault());
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.on('resize', fit);
  win.on('close', (e) => {
    if (quitting || !store.connected) { quitting = true; app.quit(); return; }
    e.preventDefault();
    win.hide();
    if (MAC) app.dock.hide();
    if (!store.trayTipShown && !hiddenTip) {
      hiddenTip = true; store.trayTipShown = true; store.save();
      if (Notification.isSupported()) new Notification({ title: 'Kuraboshi is still running', body: 'It keeps your network drives connected. Open it again from ' + (MAC ? 'the menu bar.' : 'your apps.'), ...(MAC ? {} : { icon: ICON }) }).show();
    }
  });
}
function open(page) {
  if (!win || win.isDestroyed()) return;
  if (MAC) app.dock.show();
  win.show();
  if (win.isMinimized()) win.restore();
  win.focus();
  if (page) win.webContents.send('go', page);
}
function makeTray() {
  try {
    tray = new Tray(MAC ? path.join(__dirname, 'menubarTemplate.png') : nativeImage.createFromPath(ICON).resize({ width: 24, height: 24, quality: 'best' }));
    if (!MAC) tray.on('click', () => open());       // on a Mac a click opens the menu
    trayMenu();
  } catch (e) { note(e); }           // some desktops have no place for it
}
const WORDS = { home: 'Connected at home', away: 'Connected from outside', looking: 'Looking for the server', offline: 'Not connected', wrong: 'Different server', removed: 'This ' + PC + ' was removed', homeonly: 'Only allowed at home', none: 'Not set up' };
function trayMenu() {
  if (!tray || tray.isDestroyed()) return;
  const now = JSON.stringify([engine.link, engine.list.map((d) => d.connected && d.folder)]);
  if (now === trayMenu.was) return;       // drawing it again closes it while you look at it
  trayMenu.was = now;
  tray.setToolTip('Kuraboshi: ' + WORDS[engine.link].toLowerCase());
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Open Kuraboshi', click: () => open() }, ...(store.connected ? [{ label: 'Server panel', click: () => open('panel') }] : []),
    ...engine.list.filter((d) => d.connected).map((d) => ({ label: 'Open ' + d.name, click: () => shell.openPath(drives.place(d)) })),
    { type: 'separator' }, { label: 'Quit', click: () => { quitting = true; app.quit(); } }]));
}
app.on('before-quit', () => { quitting = true; });
app.on('will-quit', () => { if (engine) engine.removeAllListeners(); });
app.on('window-all-closed', () => app.quit());

// ---------- the server's own page ----------
let panelIp = null, panelBusy = false, signedIn = 0, showing = false, panelNote = null;
const ours = (address) => { try { const u = new URL(address); return u.protocol === 'https:' && u.hostname === panelIp && u.port === ''; } catch (e) { return false; } };
const outside = (address) => { try { const u = new URL(address); if (u.protocol === 'https:') shell.openExternal(u.href); } catch (e) { /* not an address */ } };
const say = (title, text, out) => { panelNote = title ? { title, text, out: Boolean(out) } : null; fit(); tell(); };

function makePanel() {
  const own = session.fromPartition('persist:panel');
  // The server's certificate is its own, so nobody else vouches for it. Accept exactly the
  // one we kept when this PC was connected, and nothing else.
  own.setCertificateVerifyProc((r, done) => {
    let seen = '';
    try { seen = createHash('sha256').update(Buffer.from(r.certificate.data.replace(/-----[^-]+-----|\s/g, ''), 'base64')).digest('hex'); } catch (e) { /* refused below */ }
    // Only the certificate counts here: Electron remembers the answer, and ours() keeps the page at its address.
    done(seen && seen === store.certHash ? 0 : -2);
  });
  own.setPermissionRequestHandler((w, what, done) => done(['clipboard-sanitized-write', 'fullscreen', 'notifications'].includes(what)));
  panel = new WebContentsView({ webPreferences: { session: own, preload: path.join(__dirname, 'panel-preload.js'), sandbox: true, contextIsolation: true } });
  panel.setBackgroundColor('#121316');
  const w = panel.webContents;
  const go = (e, address) => { if (!ours(address)) { e.preventDefault(); outside(address); } };
  w.on('will-navigate', (e) => go(e, e.url));
  w.on('will-redirect', (e) => go(e, e.url));
  w.setWindowOpenHandler(({ url }) => { if (ours(url)) w.loadURL(url); else outside(url); return { action: 'deny' }; });
  w.on('will-prevent-unload', (e) => e.preventDefault());       // an upload can't go on at an address that stopped working
  w.on('did-fail-load', (e, code, text, url, main) => { if (main && code !== -3) { panelIp = null; say('The panel didn\'t open', 'The server stopped answering. It is tried again every few seconds.', true); } });
  w.on('render-process-gone', () => { panelIp = null; say('The panel stopped', 'It opens again in a moment.', true); });
  win.contentView.addChildView(panel);
}
function fit() {
  if (!panel || win.isDestroyed()) return;
  const [width, height] = win.getContentSize(), top = 62;
  panel.setVisible(showing && !panelNote);
  panel.setBounds({ x: 0, y: top, width, height: Math.max(0, height - top) });
}
// The page only moves to another address when the one it uses stopped working.
function followPanel() { if (showing && !engine.working.has(panelIp)) openPanel(); }
async function openPanel() {
  if (panelBusy) return;
  const ip = engine.ip;
  if (!ip) { panelIp = null; say('The server doesn\'t answer', 'The panel opens by itself as soon as the server can be reached.'); return; }
  if (panelIp && engine.working.has(panelIp)) { fit(); return; }
  panelBusy = true;
  try {
    say('Opening the server panel', '');
    if (!panel) makePanel();
    const value = await engine.server.pageSession(ip);
    panelIp = ip;
    await panel.webContents.session.cookies.set({ url: 'https://' + ip + '/', name: 'kuraboshi', value, path: '/', httpOnly: true, secure: true, sameSite: 'strict' });
    signedIn = Date.now();
    await panel.webContents.loadURL('https://' + ip + '/');
    say(null);
  } catch (e) {
    panelIp = null;
    if (!(e instanceof NoAnswer || e instanceof WrongServer || e.status)) note(e);
    say('The panel didn\'t open', e.code ? 'The server stopped answering. It is tried again every few seconds.' : e.message, true);
  } finally { panelBusy = false; }
}
// The page says so when it is signed out, for example after a month.
ipcMain.on('signed-out', (e) => {
  if (!panel || e.sender !== panel.webContents || !ours(e.senderFrame ? e.senderFrame.url : '') || Date.now() - signedIn < 60000) return;
  panelIp = null;
  openPanel();
});

// ---------- part of this PC: the menu entry, and starting by itself ----------
const quote = (p) => '"' + p.replace(/(["`$\\])/g, '\\$1').replace(/%/g, '%%') + '"';
const entry = (more) => '[Desktop Entry]\nType=Application\nName=Kuraboshi\nComment=Your server\'s drives and panel\nExec=' + quote(INSTALLED) + more + '\nIcon=kuraboshi\nTerminal=false\nCategories=Network;FileTransfer;\nStartupWMClass=kuraboshi\n';
// The download puts itself in a lasting place and in the menu, so the file you downloaded can go.
function settleIn() {
  if (MAC && starts()) setStarts(true);          // in case the app was moved since
  const from = process.env.APPIMAGE;
  if (!from) return;                      // run from the code
  try {
    if (path.resolve(from) !== INSTALLED) {
      let was = '0';
      try { was = fs.readFileSync(path.join(DATA, 'version'), 'utf8').trim(); } catch (e) { /* the first time */ }
      if (!fs.existsSync(INSTALLED) || updater.newer(app.getVersion(), was)) {
        fs.mkdirSync(DATA, { recursive: true });
        fs.copyFileSync(from, INSTALLED + '.new');
        fs.chmodSync(INSTALLED + '.new', 0o755);
        fs.renameSync(INSTALLED + '.new', INSTALLED);
        write(path.join(DATA, 'version'), app.getVersion() + '\n', 0o644);
      }
    } else write(path.join(DATA, 'version'), app.getVersion() + '\n', 0o644);
    const share = process.env.XDG_DATA_HOME || path.join(home, '.local/share');
    const icon = path.join(share, 'icons/hicolor/512x512/apps/kuraboshi.png');
    fs.mkdirSync(path.dirname(icon), { recursive: true });
    fs.writeFileSync(icon, fs.readFileSync(ICON));
    write(path.join(share, 'applications/kuraboshi.desktop'), entry(''), 0o644);
  } catch (e) { note(e); }
}
const xml = (t) => t.replace(/[&<>]/g, (c) => '&#' + c.charCodeAt(0) + ';');
const agent = () => '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n<plist version="1.0"><dict>\n<key>Label</key><string>com.kuraboshi.app</string>\n<key>AssociatedBundleIdentifiers</key><string>com.kuraboshi.app</string>\n<key>ProgramArguments</key><array><string>' + xml(process.execPath) + '</string><string>--tray</string></array>\n<key>RunAtLoad</key><true/>\n<key>ProcessType</key><string>Interactive</string>\n</dict></plist>\n';
const starts = () => fs.existsSync(AUTOSTART);
function setStarts(on) {
  if (on) write(AUTOSTART, MAC ? agent() : entry(' --tray'), 0o644);
  else fs.rmSync(AUTOSTART, { force: true });
}

// ---------- new versions ----------
const update = { text: 'You have version ' + app.getVersion() + '.', release: null, busy: false };
async function look(quiet) {
  if (update.busy) return;
  update.busy = true;
  if (!quiet) { update.text = 'Looking for a new version.'; tell(); }
  try {
    update.release = await updater.look(engine, app.getVersion());
    update.text = update.release ? 'Version ' + update.release.version + ' is ready. The app closes for a moment while it installs.' : 'You have version ' + app.getVersion() + ', the newest.';
  } catch (e) { if (!quiet) { update.text = 'That didn\'t work: ' + e.message; } }
  update.busy = false;
  tell();
}
async function install() {
  if (update.busy || !update.release) return;
  update.busy = true; update.text = 'Downloading version ' + update.release.version + '.'; tell();
  try {
    update.release = await updater.look(engine, app.getVersion()) || update.release;        // a newer one may be out since it was found
    await updater.install(engine, update.release, INSTALLED, (part) => { update.text = 'Downloading version ' + update.release.version + ': ' + part + '%'; tell(); });
    quitting = true;
    updater.startAgain(INSTALLED);
    app.exit(0);
  } catch (e) { note(e); update.text = 'That didn\'t work: ' + e.message; update.busy = false; tell(); }
}

// ---------- what the page sees and may do ----------
const extra = { tailscale: null, test: '', setup: false };
function tell() {
  if (!win || win.isDestroyed()) return;
  const s = store;
  win.webContents.send('state', {
    connected: s.connected, link: engine.link, words: WORDS[engine.link], list: engine.list, problem: engine.problem, needsSetup: engine.needsSetup, drivesSeen: Boolean(engine.info),
    pc: PC, account: { user: s.user, host: s.host, device: s.device }, folder: drives.FOLDER.replace(home, '~'), starts: starts(), version: app.getVersion(), update: { text: update.text, busy: update.busy, ready: update.release && update.release.version },
    away: { ip: s.awayIp, name: s.awayName, allowed: !engine.info || Boolean(engine.info.away_allowed), tailscale: extra.tailscale, test: extra.test }, panel: panelNote, setup: extra.setup });
}
const may = {
  ready: () => tell(),
  show: async (page) => {
    showing = page === 'panel';
    if (showing) openPanel(); else fit();
    if (page === 'away') { extra.tailscale = await tailscale.look(); tell(); }
    return null;
  },
  connect: async ({ host, name, password }) => { await engine.pair(String(host), String(name), String(password)); setStarts(true); tell(); },
  choose: ({ key, on }) => engine.choose(String(key), Boolean(on)),
  openDrive: async (key) => {
    const d = engine.list.find((x) => x.key === key);
    return d && d.connected ? shell.openPath(drives.place(d)) : null;
  },
  again: () => engine.refresh(true),
  setup: async () => {
    extra.setup = true; tell();
    try { await drives.setUp(true); } finally { extra.setup = false; tell(); }
    await engine.refresh(true);
  },
  saveSetup: () => { const file = path.join(DATA, 'setup.sh'); write(file, drives.script(), 0o644); return 'sudo sh ' + quote(file) + ' add ' + process.getuid(); },
  tailscale: async () => {
    if (extra.tailscale === 'missing') outside('https://tailscale.com/download/' + (MAC ? 'mac' : 'linux'));
    else if (extra.tailscale !== 'on') await tailscale.open(outside);
    extra.tailscale = await tailscale.look(); tell();
  },
  test: async () => {
    extra.test = 'Checking'; tell();
    try {
      await engine.server.me(store.awayIp, 10);
      extra.test = await Server.sharing(store.awayIp) ? 'It works. The panel and the network drives can both be reached from outside.' : 'The server panel can be reached from outside, but the network drives can\'t. Check that they are turned on under Devices.';
    } catch (e) { extra.test = e instanceof NoAnswer ? 'The server didn\'t answer through Tailscale. Check that both are signed in to the same Tailscale account.' : e.message; }
    tell();
  },
  starts: (on) => { setStarts(Boolean(on)); tell(); },
  look: () => look(false),
  install,
  browser: () => { if (engine.ip) outside('https://' + engine.ip + '/'); },
  leave: async () => {
    await engine.leave();
    setStarts(false);
    panelIp = null; say(null);
    await session.fromPartition('persist:panel').clearStorageData();
    tell();
  },
  removeService: async () => { await drives.setUp(false); await engine.refresh(true); },
};
ipcMain.handle('ask', async (e, what, x) => {
  if (e.sender !== win.webContents || !Object.hasOwn(may, what)) return { error: 'That isn\'t something the app does.' };
  try { return { result: await may[what](x) }; } catch (ex) { if (!(ex.status !== undefined || ex instanceof NoAnswer || ex instanceof WrongServer || ex instanceof drives.DriveTrouble)) note(ex); return { error: ex.message, code: ex.code }; }
});
