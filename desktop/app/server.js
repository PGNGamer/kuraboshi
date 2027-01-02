// Talks to Kuraboshi. The server makes its own certificate, so on the first connection we
// keep its fingerprint, and from then on accept nothing else.
'use strict';
const https = require('https');
const net = require('net');
const dns = require('dns');
const os = require('os');
const { createHash } = require('crypto');
const { MAC, PC } = require('./store');

class Refused extends Error { constructor(status, text) { super(text); this.status = status; } }       // the server answered, and said no
class NoAnswer extends Error { constructor() { super('The server didn\'t answer.'); } }
class WrongServer extends Error { constructor() { super('Another server answered at that address.'); } }

const hash = (data) => createHash('sha256').update(data).digest('hex');
// The same answer whether the address is written short or long
const fetchBody = (res) => new Promise((ok, no) => { const parts = []; let n = 0; res.on('data', (d) => { n += d.length; if (n > 5e6) res.destroy(new NoAnswer()); else parts.push(d); }); res.on('end', () => ok(Buffer.concat(parts).toString())); res.on('error', no); });

class Server {
  constructor(store) { this.store = store; }

  // open: hands over the answer as it comes in, for big files. Then seconds is how long it may be silent.
  send(ip, method, path, { body, signed = true, seconds = 20, pin = this.store.certHash, saw, open = false } = {}) {
    return new Promise((ok, no) => {
      const data = method === 'GET' ? null : JSON.stringify(body || {});
      let settled = false;
      const end = (fn, x) => { if (!settled) { settled = true; clearTimeout(stop); fn(x); } };
      const req = https.request({ host: ip, port: 443, method, path, agent: false, rejectUnauthorized: false,
        headers: { 'X-Kuraboshi': '1', ...(signed ? { Authorization: 'Bearer ' + this.store.key } : {}), ...(data ? { 'Content-Type': 'application/json', 'Content-Length': Buffer.byteLength(data) } : {}) } });
      const stop = setTimeout(() => { req.destroy(); end(no, new NoAnswer()); }, seconds * 1000);
      req.on('socket', (s) => s.on('secureConnect', () => {
        // Nothing of ours has gone out yet: the key and the password are only written after this.
        const cert = s.getPeerCertificate();
        const seen = cert && cert.raw ? hash(cert.raw) : '';
        if (saw) saw(seen);
        if (!seen || (pin && seen !== pin) || (!pin && !saw)) { req.destroy(); end(no, new WrongServer()); return; }
        if (data) req.write(data);
        req.end();
      }));
      req.on('response', async (res) => { if (open) { res.setTimeout(seconds * 1000, () => res.destroy(new NoAnswer())); end(ok, res); return; } try { end(ok, { status: res.statusCode, headers: res.headers, text: await fetchBody(res) }); } catch (e) { end(no, new NoAnswer()); } });
      req.on('error', () => end(no, new NoAnswer()));
    });
  }

  static read(answer) {
    let found = null;
    try { found = JSON.parse(answer.text); } catch (e) { /* not ours */ }
    if (answer.status >= 200 && answer.status < 300 && found && typeof found === 'object') return found;
    throw new Refused(answer.status, (found && typeof found.detail === 'string' && found.detail) || 'The server had a problem (' + answer.status + ').');
  }

  async ask(ip, method, path, options) { return Server.read(await this.send(ip, method, path, options)); }

  // The numbers behind a name, so the page and the drives go to the same place
  static async find(host) {
    if (net.isIPv4(host)) return [host];
    const look = dns.promises.lookup(host, { all: true, family: 4 }).then((all) => [...new Set(all.map((a) => a.address))], () => []);
    return Promise.race([look, new Promise((ok) => setTimeout(ok, 5000, []))]);
  }

  // First connection: prove who you are once, and get a key for this PC
  async pair(typed, name, password) {
    const host = (typed || '').trim().replace(/^[a-z]+:\/\//i, '').split('/')[0].split(':')[0].trim();
    if (!/^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$/.test(host)) throw new Refused(400, 'Type the server\'s address, such as kuraboshi.local or 192.168.1.50.');
    const addresses = await Server.find(host);
    if (!addresses.length) throw new Refused(0, '"' + host + '" can\'t be found on this network. Try the number address shown on the server\'s own screen.');
    let ip = null, pin = null;
    for (const a of addresses) {
      try { await this.send(a, 'GET', '/api/state', { signed: false, seconds: 6, pin: null, saw: (h) => { pin = h; } }); ip = a; break; } catch (e) { if (!(e instanceof NoAnswer)) throw e; }
    }
    if (!ip) throw new Refused(0, 'Nothing answered at ' + host + '. Is the server on, and is this ' + PC + ' on the same network?' + (MAC ? ' If your Mac asked about devices on your local network, it has to be allowed: System Settings, Privacy & Security, Local Network.' : ''));
    const device = os.hostname().split('.')[0] || (MAC ? 'Mac' : 'Linux PC');
    let made;
    try {
      const answer = await this.send(ip, 'POST', '/api/devices/pair', { body: { name: name.trim(), password, device }, signed: false, seconds: 30, pin });
      if (answer.status === 404 || answer.status === 405) throw new Refused(404, 'This server needs a newer Kuraboshi. Open its page, choose Updates, and install the newest version.');
      made = Server.read(answer);
    } catch (e) { throw e instanceof NoAnswer ? new Refused(0, 'The server stopped answering. Try again.') : e; }
    Object.assign(this.store, { host, homeIp: ip, certHash: pin, user: name.trim(), device, key: made.token, smbPassword: null });
    this.store.save();
  }

  me(ip, seconds = 10) { return this.ask(ip, 'GET', '/api/devices/me', { seconds }); }

  // A long random password for this PC's network drives only
  async newDrivePassword(ip) {
    const a = await this.ask(ip, 'POST', '/api/devices/drives', { seconds: 60 });
    this.store.smbUser = a.user; this.store.smbPassword = a.password;
    this.store.save();
  }

  // How many files this PC has open on one drive, or null when the server can't say
  async filesOpen(ip, key) {
    try { const { files } = await this.ask(ip, 'GET', '/api/devices/open', { seconds: 10 }); return files ? files[key] || 0 : null; } catch (e) { return null; }
  }

  // Signs the page inside the app in. Gives back the cookie's value.
  async pageSession(ip) {
    const answer = await this.send(ip, 'POST', '/api/devices/session');
    Server.read(answer);
    const cookie = (answer.headers['set-cookie'] || []).find((c) => c.startsWith('kuraboshi='));
    if (!cookie) throw new NoAnswer();
    return cookie.split(';')[0].slice('kuraboshi='.length);
  }

  // A file the server hands out to its own devices, piece by piece
  async file(ip, path) {
    if (!ip) throw new NoAnswer();
    const res = await this.send(ip, 'GET', path, { open: true, seconds: 30 });
    if (res.statusCode === 200) return res;
    return Server.read({ status: res.statusCode, text: await fetchBody(res) });
  }

  leave(ip) { return this.ask(ip, 'POST', '/api/devices/leave', { seconds: 8 }); }

  // Is file sharing reachable? Some networks block it while web pages work.
  static sharing(ip) {
    return new Promise((ok) => {
      const s = net.connect({ host: ip, port: 445 });
      const end = (yes) => { s.destroy(); ok(yes); };
      s.setTimeout(4000, () => end(false)); s.on('connect', () => end(true)); s.on('error', () => end(false));
    });
  }
}
module.exports = { Server, Refused, NoAnswer, WrongServer, hash };
