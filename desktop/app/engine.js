// Finds the server, at home first and then through Tailscale, and keeps the network
// drives pointed at whichever address works. The same rules as in the Windows app.
'use strict';
const { EventEmitter } = require('events');
const { Server, Refused, NoAnswer, WrongServer } = require('./server');
const drives = require('./drives');
const { note } = require('./store');

// One slow answer during a big copy means nothing. Only what keeps being so counts.
const SURE = 3;
const isAway = (ip) => { const b = (ip || '').split('.').map(Number); return b.length === 4 && b[0] === 100 && b[1] >= 64 && b[1] < 128; };
const expected = (e) => e instanceof NoAnswer || e instanceof WrongServer || e instanceof Refused || e instanceof drives.DriveTrouble;

class Engine extends EventEmitter {
  constructor(store) {
    super();
    this.store = store;
    this.server = new Server(store);
    this.reset();
    this.queue = Promise.resolve();
    this.busy = 0;
  }
  reset() {
    Object.assign(this, { link: this.store.connected ? 'looking' : 'none', ip: null, info: null, working: new Set(), list: [], problem: null, needsSetup: false, missed: 0, off: 0, strangers: new Set() });
    this.counts = { gone: {}, dead: {}, idle: {}, silent: {} };
  }
  start() { this.timer = setInterval(() => this.refresh(), 15000); return this.refresh(); }

  // One thing at a time. What the clock asks for is skipped while something is going on.
  one(work) { this.busy++; const next = this.queue.then(work).finally(() => { this.busy--; }); this.queue = next.catch(() => {}); return next; }
  refresh(wait) { return this.busy && !wait ? Promise.resolve() : this.one(() => this.round()); }

  async round() {
    try {
      await this.look();
      if (this.link === 'home' || this.link === 'away') { this.counts.silent = {}; await this.putRight(); }
      else if (this.link === 'removed') for (const c of this.store.drives) await this.drop(c, true);
      else if (this.store.connected) await this.letGo();
    } catch (e) { if (!expected(e)) note(e); this.problem = e.message; }
    this.emit('changed');
  }

  async look() {
    const s = this.store;
    if (!s.connected) { this.link = 'none'; this.ip = this.info = null; return; }
    const tries = [...new Set([...await Server.find(s.host), s.homeIp, s.awayIp].filter(Boolean))].sort((a, b) => (a === s.awayIp || isAway(a)) - (b === s.awayIp || isAway(b)));
    const answers = await Promise.all(tries.map(async (ip) => {
      try { return { ip, info: await this.server.me(ip) }; } catch (e) {
        if (!expected(e)) throw e;
        return { ip, link: e instanceof WrongServer ? 'wrong' : e.status === 401 ? 'removed' : e.status === 403 ? 'homeonly' : 'offline' };
      }
    }));
    this.working = new Set(answers.filter((a) => a.info).map((a) => a.ip));
    this.strangers = new Set(answers.filter((a) => a.link === 'wrong').map((a) => a.ip));
    const best = answers.find((a) => a.info);
    const last = this.ip && answers.find((a) => a.ip === this.ip);
    if (this.ip && this.info && !(best && best.ip === this.ip) && (!last || last.link === 'offline') && this.missed < SURE - 1 && await Server.sharing(this.ip)) {
      this.missed++;                // only too busy to answer: its drives still work, so stay with it
      this.working.add(this.ip);
      return;
    }
    this.missed = 0;
    if (!best) {
      this.ip = null;
      this.link = ['removed', 'homeonly', 'wrong'].find((l) => answers.some((a) => a.link === l)) || 'offline';
      for (const d of this.list) d.connected = false;
      return;
    }
    this.ip = best.ip; this.info = best.info;
    const away = best.ip === s.awayIp || isAway(best.ip);
    this.link = away ? 'away' : 'home';
    if (!away) s.homeIp = best.ip;
    if (best.info.away_ip) { s.awayIp = best.info.away_ip; s.awayName = best.info.away_name; }
    s.save();
  }

  // A drive whose server is gone makes file managers hang, so it goes until the server is back.
  // While file sharing still answers there, it stays: only the web page is down, and a copy may be running.
  async letGo() {
    const now = await drives.list();
    for (const c of this.store.drives) {
      const there = now[c.key];
      if (!there || (!this.strangers.has(there) && await Server.sharing(there))) delete this.counts.silent[c.key];
      else if (this.count('silent', c.key) > SURE) await this.drop(c, true);
    }
  }

  // Puts it in the Kuraboshi folder. When something else has that name, only this drive has to wait.
  async show(d) {
    try { await drives.link(d); } catch (e) { if (!expected(e)) throw e; d.problem = e.message; }
  }

  count(of, key) { return (this.counts[of][key] = (this.counts[of][key] || 0) + 1); }

  async putRight() {
    const s = this.store, { gone, dead, idle } = this.counts;
    const info = this.info;
    for (const d of info.drives) delete gone[d.key];
    for (const old of s.drives.filter((c) => !info.drives.some((d) => d.key === c.key))) {      // one this account may no longer open
      const times = this.count('gone', old.key);
      if (times < SURE || (await this.drop(old, times > 2 * SURE) && times <= 2 * SURE)) continue;
      delete gone[old.key];
      s.drives = s.drives.filter((c) => c !== old);
    }
    for (const d of info.drives) if (!s.drives.some((c) => c.key === d.key)) s.drives.push({ key: d.key, on: true });
    const names = drives.names(info.drives);
    this.list = info.drives.map((d) => {
      const was = this.list.find((l) => l.key === d.key);
      return { key: d.key, name: d.name, folder: names[d.key], edit: d.mode === 2, on: s.drives.find((c) => c.key === d.key).on, connected: Boolean(was && was.connected) };
    });
    s.save();
    this.emit('changed');

    this.problem = null;
    const none = () => { for (const d of this.list) d.connected = false; };
    this.needsSetup = !await drives.ready();
    if (this.needsSetup) return none();
    if (!info.network_drives) {
      this.problem = 'Network drives are turned off on the server. The owner can turn them on in the server panel, under Devices.';
      if (++this.off >= SURE) for (const c of s.drives) await this.drop(c, this.off > 2 * SURE);
      return none();
    }
    this.off = 0;
    if (!await Server.sharing(this.ip)) {
      this.problem = 'The server answers, but file sharing doesn\'t get through on this network. Some networks block it.';
      return none();
    }
    let renewed = false;
    if (!info.has_password || !s.smbPassword) { await this.server.newDrivePassword(this.ip); renewed = true; }
    const now = await drives.list();
    for (const d of this.list) {
      const choice = s.drives.find((c) => c.key === d.key);
      const there = now[d.key];
      d.problem = null;
      if (!choice.on) { d.problem = await this.drop(choice, false); d.connected = Boolean(d.problem); continue; }
      if (there === this.ip && !renewed) { d.connected = true; await this.show(d); continue; }
      if (there) {
        // Never pull a drive away in the middle of a copy: it only moves when nothing on it is
        // open, unless the address it uses has been silent for a while.
        if (await Server.sharing(there)) delete dead[d.key]; else this.count('dead', d.key);
        let stuck = Boolean(await this.drop(choice, renewed || dead[d.key] >= SURE));
        // A folder window is enough to hold a drive back. At home that would leave every copy
        // going the slow way, through Tailscale. Only an open file is worth waiting for.
        if (stuck && this.link === 'home' && (there === s.awayIp || isAway(there))) {
          if (await this.server.filesOpen(this.ip, d.key) === 0) stuck = this.count('idle', d.key) < 2 || Boolean(await this.drop(choice, true)); else delete idle[d.key];
          if (stuck) d.problem = 'This drive still goes through Tailscale, which is slower. It moves to your home network by itself once the files on it are closed.';
        }
        if (stuck) { d.connected = true; continue; }
        delete dead[d.key]; delete idle[d.key];
      }
      let error = await drives.connect(d, this.ip, s.smbUser, s.smbPassword);
      if (error && error.code === 'EACCES' && !renewed) {
        await this.server.newDrivePassword(this.ip);
        renewed = true;
        error = await drives.connect(d, this.ip, s.smbUser, s.smbPassword);
      }
      d.connected = !error;
      d.problem = error ? error.message : null;
      if (!error) await this.show(d);
      this.emit('changed');
    }
  }

  // Takes a drive away. Says why when it can't.
  async drop(choice, force) {
    try { await drives.disconnect(choice.key, force); return null; } catch (e) { if (!expected(e)) throw e; return e.message; }
  }

  async choose(key, on) {
    const problem = await this.one(async () => {
      const choice = this.store.drives.find((c) => c.key === key);
      if (!choice) return null;
      const wrong = on ? null : await this.drop(choice, false);
      if (!wrong) { choice.on = on; this.store.save(); }
      return wrong;
    });
    if (!problem) { await this.refresh(true); return null; }
    const d = this.list.find((x) => x.key === key);
    if (d) d.problem = problem;
    this.emit('changed');
    return problem;
  }

  async pair(host, name, password) {
    await this.one(async () => { await this.server.pair(host, name, password); this.reset(); });
    await this.refresh(true);
  }

  // Signs this PC out: drives go, the key stops working, and nothing is remembered.
  async leave() {
    await this.one(async () => {
      for (const c of this.store.drives) await this.drop(c, true);
      for (const ip of new Set([this.ip, this.store.homeIp, this.store.awayIp].filter(Boolean))) {
        try { await this.server.leave(ip); break; } catch (e) { if (!expected(e)) throw e; }
      }
      drives.unlink();
      this.store.forget();
      this.reset();
    });
    this.emit('changed');
  }
}
module.exports = { Engine, isAway };
