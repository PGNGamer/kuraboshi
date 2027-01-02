// What this computer remembers, in a file that only your account on it can read. Your password is never kept.
'use strict';
const fs = require('fs');
const path = require('path');
const os = require('os');

const home = os.homedir();
const MAC = process.platform === 'darwin';
const PC = MAC ? 'Mac' : 'PC';
const support = path.join(home, 'Library/Application Support/Kuraboshi');
const DATA = MAC ? support : path.join(process.env.XDG_DATA_HOME || path.join(home, '.local/share'), 'Kuraboshi');
const CONFIG = MAC ? support : path.join(process.env.XDG_CONFIG_HOME || path.join(home, '.config'), 'Kuraboshi');
const FILE = path.join(CONFIG, 'settings.json');
const KEEP = ['host', 'homeIp', 'awayIp', 'awayName', 'certHash', 'user', 'device', 'smbUser', 'key', 'smbPassword', 'trayTipShown', 'drives'];

function write(file, text, mode = 0o600) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file + '.new', text, { mode });
  fs.chmodSync(file + '.new', mode);
  fs.renameSync(file + '.new', file);
}

class Store {
  constructor() {
    this.drives = [];
    try { const s = JSON.parse(fs.readFileSync(FILE, 'utf8')); for (const k of KEEP) if (s[k] != null) this[k] = s[k]; } catch (e) { /* the first time */ }
    if (!Array.isArray(this.drives)) this.drives = [];
  }
  get connected() { return Boolean(this.key && this.certHash); }
  save() {
    const text = JSON.stringify(Object.fromEntries(KEEP.map((k) => [k, this[k]])), null, 1);
    if (text === this.saved) return;
    fs.mkdirSync(CONFIG, { recursive: true, mode: 0o700 });
    write(FILE, text);
    this.saved = text;
  }
  forget() { for (const k of KEEP) this[k] = null; this.drives = []; this.save(); }
}

function note(e) {
  try {
    const file = path.join(CONFIG, 'problems.txt');
    fs.mkdirSync(CONFIG, { recursive: true, mode: 0o700 });
    if (fs.existsSync(file) && fs.statSync(file).size > 200000) fs.unlinkSync(file);
    fs.appendFileSync(file, new Date().toISOString() + ' ' + (e && e.stack || e) + '\n\n', { mode: 0o600 });
  } catch (x) { /* nowhere to write */ }
}
module.exports = { Store, MAC, PC, DATA, CONFIG, write, note, home };
