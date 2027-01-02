// New versions of this app come from the same GitHub releases as the server's.
'use strict';
const fs = require('fs');
const { spawn } = require('child_process');
const { createHash } = require('crypto');
const path = require('path');
const { net } = require('electron');
const { MAC, DATA } = require('./store');
const LIST = MAC ? 'mac-' + process.arch + '.json' : 'linux.json', KIND = MAC ? /^[A-Za-z0-9._-]+\.zip$/ : /^[A-Za-z0-9._-]+\.AppImage$/;
const SOURCE = process.env.KURABOSHI_UPDATES || 'https://github.com/PGNGamer/kuraboshi/releases/latest/download/';

const newer = (a, b) => { const x = a.split('.').map(Number), y = b.split('.').map(Number); for (let i = 0; i < 3; i++) if ((x[i] || 0) !== (y[i] || 0)) return (x[i] || 0) > (y[i] || 0); return false; };
async function get(file, seconds) {
  let r;
  try { r = await net.fetch(SOURCE + file, { signal: AbortSignal.timeout(seconds * 1000), cache: 'no-store' }); } catch (e) { throw new Error('GitHub couldn\'t be reached.'); }
  if (!r.ok) throw new Error(r.status === 404 ? 'There is no ' + (MAC ? 'Mac' : 'Linux') + ' app in the newest release.' : 'GitHub couldn\'t be reached.');
  return r;
}
async function look(now) {
  const r = await (await get(LIST, 20)).json();
  if (!/^\d+\.\d+\.\d+$/.test(r.version) || !KIND.test(r.file) || !/^[0-9a-f]{64}$/.test(r.sha256)) throw new Error('The update server\'s answer couldn\'t be read.');
  return newer(r.version, now) ? r : null;
}
// Downloads it, checks that it is complete, and puts it in place of the old one.
async function install(release, to, progress) {
  const app = to;
  if (MAC) to = path.join(DATA, 'update.zip');
  const r = await get(release.file, 1800), total = Number(r.headers.get('content-length')) || 0;
  const sum = createHash('sha256'), f = fs.openSync(to + '.new', 'w', 0o755);
  let got = 0, said = -1;
  try {
    for await (const part of r.body) {
      sum.update(part); fs.writeSync(f, part); got += part.length;
      const p = total ? Math.floor(got / total * 100) : 0;
      if (p !== said) { said = p; progress(p); }
    }
  } catch (e) { throw new Error('The download broke off. Try again.'); } finally { fs.closeSync(f); }
  if (sum.digest('hex') !== release.sha256) { fs.unlinkSync(to + '.new'); throw new Error('The download is damaged, so it wasn\'t used.'); }
  if (MAC) return swap(to + '.new', app);
  fs.chmodSync(to + '.new', 0o755);
  fs.renameSync(to + '.new', to);
}
// On a Mac the app is a folder: unpack the new one beside the old one, and trade places.
async function swap(zip, app) {
  const beside = path.join(path.dirname(app), '.Kuraboshi-new'), old = path.join(path.dirname(app), '.Kuraboshi-old');
  const gone = (p) => fs.rmSync(p, { recursive: true, force: true });
  try {
    gone(beside); gone(old);
    await new Promise((ok, no) => spawn('/usr/bin/ditto', ['-x', '-k', zip, beside], { stdio: 'ignore' }).on('error', no).on('close', (code) => (code ? no(new Error('ditto ' + code)) : ok())));
    fs.accessSync(path.join(beside, 'Kuraboshi.app/Contents/MacOS/Kuraboshi'), fs.constants.X_OK);
    fs.renameSync(app, old);
    try { fs.renameSync(path.join(beside, 'Kuraboshi.app'), app); } catch (e) { fs.renameSync(old, app); throw e; }
    gone(old);
  } catch (e) { throw new Error('macOS didn\'t let the app replace itself (' + (e.code || e.message) + '). Download the new one from the server panel, under Devices, and put it in Applications.'); } finally { gone(beside); fs.rmSync(zip, { force: true }); }
}
// A moment later, when this one has gone. Its own settings (APPIMAGE and so on) must not go along.
function startAgain(file) {
  const env = { ...process.env };
  for (const k of ['APPIMAGE', 'APPDIR', 'OWD', 'ARGV0', 'LD_LIBRARY_PATH']) delete env[k];
  spawn('/bin/sh', ['-c', MAC ? 'sleep 2; exec /usr/bin/open "$0"' : 'sleep 2; exec "$0"', file], { detached: true, stdio: 'ignore', env, cwd: '/' }).unref();
}
module.exports = { look, install, newer, startAgain };
