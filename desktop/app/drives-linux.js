// The network drives as folders in ~/Kuraboshi. Linux only lets an administrator connect a
// drive, so a small service, set up once with your password, does that part (drives-service).
'use strict';
const fs = require('fs');
const net = require('net');
const path = require('path');
const { spawn } = require('child_process');
const { home } = require('./store');
const { DriveTrouble, names } = require('./drive-names');

const SOCKET = '/run/kuraboshi-drives.sock';
const BASE = '/run/kuraboshi-drives/' + process.getuid();
const FOLDER = path.join(home, 'Kuraboshi');

const WORDS = {
  EACCES: 'The server didn\'t accept this PC for that drive.', ENOENT: 'The server doesn\'t share that drive right now.', ENXIO: 'The server doesn\'t share that drive right now.',
  ENODEV: 'This Linux system can\'t use network drives: its kernel has no "cifs".', EBUSY: 'Something on this drive is still open. Close it and try again.',
  EHOSTDOWN: 'The server stopped answering.', ETIMEDOUT: 'The server stopped answering.', EHOSTUNREACH: 'The server stopped answering.', ECONNREFUSED: 'The server stopped answering.',
};

function ask(what, seconds = 90) {
  return new Promise((ok, no) => {
    const s = net.connect(SOCKET);
    let text = '';
    s.setTimeout(seconds * 1000, () => s.destroy(new Error('silent')));
    s.on('connect', () => s.write(JSON.stringify(what) + '\n'));
    s.on('data', (d) => { text += d; });
    s.on('error', () => no(new DriveTrouble('The part that connects drives doesn\'t answer.', 'GONE')));
    s.on('end', () => {
      let a = {};
      try { a = JSON.parse(text); } catch (e) { /* it stopped halfway */ }
      if (a.ok) ok(a); else no(new DriveTrouble(WORDS[a.error] || 'The drive couldn\'t be connected' + (a.error ? ' (' + a.error + ')' : '') + '.', a.error));
    });
  });
}

const ready = () => ask({ do: 'list' }, 5).then(() => true, () => false);
const list = async () => (await ask({ do: 'list' })).drives;       // { key: the address it uses }
const connect = (d, ip, user, password) => ask({ do: 'connect', key: d.key, ip, user, password }).then(() => null, (e) => e);
const disconnect = (key, force) => ask({ do: 'disconnect', key, force });

const ours = (file) => { try { return fs.readlinkSync(file).startsWith(BASE + '/'); } catch (e) { return false; } };
const entries = () => { try { return fs.readdirSync(FOLDER).map((n) => path.join(FOLDER, n)).filter(ours); } catch (e) { return []; } };
const spot = (d) => path.join(FOLDER, d.folder);
const place = (d) => (ours(spot(d)) ? spot(d) : path.join(BASE, d.key));         // what "Open" opens

// ~/Kuraboshi/NAME leads to the drive. Anything there that isn't a link of ours is left alone.
function link(d) {
  const at = spot(d), to = path.join(BASE, d.key);
  for (const old of entries()) if (old !== at && fs.readlinkSync(old) === to) fs.unlinkSync(old);       // it had another name
  if (ours(at) && fs.readlinkSync(at) === to) return;
  fs.mkdirSync(FOLDER, { recursive: true });
  if (ours(at)) fs.unlinkSync(at);
  try { fs.symlinkSync(to, at); } catch (e) { throw new DriveTrouble('There is something else called "' + d.folder + '" in your Kuraboshi folder. Rename it, and the drive shows up there.'); }
  bookmark(true);
}

// The folder beside the others at the side of the file manager: GNOME and its relatives, then KDE
function bookmark(on) {
  const url = 'file://' + FOLDER.split('/').map(encodeURIComponent).join('/');
  const change = (file, work) => { try { const old = fs.readFileSync(file, 'utf8'), now = work(old); if (now !== old) { fs.writeFileSync(file + '.kuraboshi', now); fs.renameSync(file + '.kuraboshi', file); } } catch (e) { /* this file manager isn't here */ } };
  change(path.join(process.env.XDG_CONFIG_HOME || path.join(home, '.config'), 'gtk-3.0/bookmarks'), (t) => {
    const rest = t.split('\n').filter((l) => l && l.split(' ')[0] !== url);
    return [...rest, ...(on ? [url + ' Kuraboshi'] : [])].join('\n') + '\n';
  });
  change(path.join(process.env.XDG_DATA_HOME || path.join(home, '.local/share'), 'user-places.xbel'), (t) => {
    const has = t.includes('<bookmark href="' + url + '">');
    if (on && !has) return t.replace(/<\/xbel>\s*$/, ' <bookmark href="' + url + '">\n  <title>Kuraboshi</title>\n  <info>\n   <metadata owner="http://freedesktop.org">\n    <bookmark:icon name="kuraboshi"/>\n   </metadata>\n  </info>\n </bookmark>\n</xbel>\n');
    return !on && has ? t.replace(new RegExp(' *<bookmark href="' + url.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '">[\\s\\S]*?</bookmark>\\n?'), '') : t;
  });
}

function unlink() {
  for (const e of entries()) fs.unlinkSync(e);
  try { fs.rmdirSync(FOLDER); } catch (e) { /* you keep something of yours in it */ }
  bookmark(false);
}

// Sets the service up, or takes it away. Linux itself asks for the administrator's password.
// The script goes in directly: an administrator can't look into this app's own file.
const script = () => fs.readFileSync(path.join(__dirname, 'setup.sh'), 'utf8')
  .replace('@SERVICE@', fs.readFileSync(path.join(__dirname, 'drives-service'), 'utf8').trimEnd());
function setUp(on) {
  return new Promise((ok, no) => {
    const p = spawn('pkexec', ['/bin/sh', '-s', '--', on ? 'add' : 'remove', String(process.getuid())], { stdio: ['pipe', 'pipe', 'pipe'] });
    let said = '';
    p.stderr.on('data', (d) => { said += d; }); p.stdout.resume(); p.stdin.on('error', () => {});
    p.on('error', () => no(new DriveTrouble('This Linux system has no window to ask for the administrator\'s password (pkexec).', 'NOPKEXEC')));
    p.on('close', (code) => {
      if (code === 0) return ok();
      if (code === 126) return no(new DriveTrouble('You closed the password window, so nothing was changed.'));
      if (code === 127 && /polkit|authori/i.test(said)) return no(new DriveTrouble('Linux didn\'t allow it. You need an administrator\'s password on this PC.'));
      return no(new DriveTrouble('The setup didn\'t work: ' + (said.trim().split('\n').pop() || 'error ' + code)));
    });
    p.stdin.end(script());
  });
}
module.exports = { ready, list, connect, disconnect, names, link, unlink, place, setUp, script, DriveTrouble, FOLDER, BASE };
