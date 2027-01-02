// The network drives as folders in ~/Kuraboshi, connected by macOS itself, without an
// administrator. They also show up in the Finder's sidebar, like any other server.
'use strict';
const fs = require('fs');
const path = require('path');
const { spawn } = require('child_process');
const { home } = require('./store');
const { DriveTrouble, names } = require('./drive-names');

const FOLDER = path.join(home, 'Kuraboshi');
// What macOS answers: errno numbers, or its own negative ones
const WORDS = {
  1: 'The server didn\'t accept this Mac for that drive.', 13: 'The server didn\'t accept this Mac for that drive.', 80: 'The server didn\'t accept this Mac for that drive.',
  2: 'The server doesn\'t share that drive right now.', '-6003': 'The server doesn\'t share that drive right now.', 16: 'Something on this drive is still open. Close it and try again.',
  17: 'This Mac already has that drive connected in another way. Eject it in the Finder, and it comes back here.',
  60: 'The server stopped answering.', 61: 'The server stopped answering.', 64: 'The server stopped answering.', 65: 'The server stopped answering.',
};
const DENIED = ['1', '13', '80'];

function run(program, args, { input, seconds = 60 } = {}) {
  return new Promise((ok) => {
    const p = spawn(program, args, { stdio: ['pipe', 'pipe', 'pipe'], env: { ...process.env, LC_ALL: 'en_US.UTF-8' } });
    let out = '', said = '';
    const stop = setTimeout(() => { p.kill('SIGKILL'); ok({ code: 60, out, said: 'no answer' }); }, seconds * 1000);
    p.stdout.on('data', (d) => { out += d; }); p.stderr.on('data', (d) => { said += d; });
    p.stdin.on('error', () => {});
    p.on('error', () => { clearTimeout(stop); ok({ code: 127, out, said: program + ' is missing' }); });
    p.on('close', (code) => { clearTimeout(stop); ok({ code, out, said }); });
    p.stdin.end(input || '');
  });
}

// What is connected now: { key: { ip, at } }. macOS answers this without asking the server.
async function mounts() {
  const { code, out, said } = await run('/sbin/mount', ['-t', 'smbfs'], { seconds: 10 });
  if (code) throw new DriveTrouble('macOS didn\'t say which drives are connected: ' + said.trim());
  const found = {};
  for (const line of out.split('\n')) {
    const m = /^\/\/(?:[^@/]*@)?([^/:]+)(?::\d+)?\/(\S+) on (.+) \(smbfs[^()]*\)$/.exec(line);
    if (m && m[3].startsWith(FOLDER + '/')) found[decodeURIComponent(m[2])] = { ip: m[1], at: m[3] };
  }
  return found;
}
let seen = {};
const look = async () => { seen = await mounts(); return seen; };
const ready = async () => true;
const list = async () => Object.fromEntries(Object.entries(await look()).map(([key, m]) => [key, m.ip]));
const place = (d) => (seen[d.key] ? seen[d.key].at : path.join(FOLDER, d.folder));

// The name and password go in this way, not on a command line that others on this Mac could read.
const script = (a) => `
ObjC.import('Foundation'); ObjC.import('NetFS');
ObjC.bindFunction('NetFSMountURLSync', ['int', ['id', 'id', 'id', 'id', 'id', 'id', 'void *']]);
const a = ${JSON.stringify(a)};
const how = (o) => { const d = $.NSMutableDictionary.alloc.init; for (const k in o) d.setObjectForKey($(o[k]), $(k)); return d; };
String($.NetFSMountURLSync($.NSURL.URLWithString($('smb://' + a.ip + '/' + a.key)), $.NSURL.fileURLWithPath($(a.at)), $(a.user), $(a.password),
  how({ UIOption: 'NoUI', ...(a.ip.startsWith('127.') ? { AllowLoopback: true } : {}) }), how({ MountAtMountDir: true, SoftMount: true }), null));
`;
async function connect(d, ip, user, password) {
  const at = path.join(FOLDER, d.folder);
  const taken = new DriveTrouble('There is something else called "' + d.folder + '" in your Kuraboshi folder. Rename it, and the drive shows up there.');
  try {
    fs.mkdirSync(at, { recursive: true });
    fs.chmodSync(FOLDER, 0o700);            // for your account on this Mac only
    if (fs.readdirSync(at).some((n) => n !== '.DS_Store')) return taken;
  } catch (e) { return taken; }
  const { code, out, said } = await run('/usr/bin/osascript', ['-l', 'JavaScript', '-'], { input: script({ key: d.key, ip, user, password, at }), seconds: 90 });
  const answer = code ? String(code === 60 ? 60 : '') : out.trim();
  await look();
  if (answer === '0' && seen[d.key]) return null;
  clear(at);
  return new DriveTrouble(WORDS[answer] || 'The drive couldn\'t be connected (' + (answer || said.trim().split('\n').pop() || 'no answer') + ').', DENIED.includes(answer) ? 'EACCES' : answer);
}

const clear = (at) => { try { fs.rmSync(path.join(at, '.DS_Store'), { force: true }); fs.rmdirSync(at); } catch (e) { /* it holds something of yours */ } };
async function disconnect(key, force) {
  const m = (await look())[key];
  if (!m) return;
  const { code, said } = await run('/sbin/umount', [...(force ? ['-f'] : []), m.at], { seconds: 30 });
  await look();
  if (seen[key]) throw new DriveTrouble(/busy/i.test(said) ? WORDS[16] : 'The drive couldn\'t be disconnected: ' + (said.trim().split('\n').pop() || code) + '.', 'EBUSY');
  clear(m.at);
}
// It was renamed on the server: it gets its new folder the next time nothing on it is open.
async function link(d) {
  if (seen[d.key] && path.basename(seen[d.key].at) !== d.folder) { try { await disconnect(d.key, false); } catch (e) { /* later */ } }
}
function unlink() { clear(FOLDER); }
module.exports = { ready, list, connect, disconnect, names, link, unlink, place, setUp: async () => {}, script: () => '', DriveTrouble, FOLDER };
