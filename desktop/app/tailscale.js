// The private connection for when you're not at home. Tailscale is its own program with its
// own sign-in; this only looks at how it is doing, and opens its sign-in page.
'use strict';
const fs = require('fs');
const { spawn } = require('child_process');
const { MAC } = require('./store');
// On a Mac the program you click is also the one that answers questions.
const INSIDE = '/Applications/Tailscale.app/Contents/MacOS/Tailscale';
const program = () => (MAC && fs.existsSync(INSIDE) ? INSIDE : 'tailscale');
function run(args, seconds, onText) {
  return new Promise((ok) => {
    const p = spawn(program(), args, { stdio: ['ignore', 'pipe', 'pipe'], env: { ...process.env, ...(MAC ? { TAILSCALE_BE_CLI: '1' } : {}) } });
    let out = '', all = '';
    const stop = setTimeout(() => p.kill(), seconds * 1000);
    const take = (d) => { all += d; if (onText) onText(all); };
    p.stdout.on('data', (d) => { out += d; take(d); }); p.stderr.on('data', take);
    p.on('error', () => { clearTimeout(stop); ok(null); });
    p.on('close', (code) => { clearTimeout(stop); ok({ code, out }); });
  });
}
async function look() {
  const r = await run(['status', '--json'], 8);
  if (!r) return 'missing';
  try {
    const state = JSON.parse(r.out).BackendState;
    return state === 'Running' ? 'on' : ['NeedsLogin', 'NoState', 'NeedsMachineAuth'].includes(state) ? 'signedout' : 'off';
  } catch (e) { return 'off'; }
}
// Without administrator rights this works only when Linux allows it. The page says what to type otherwise.
function open(outside) {
  if (MAC && program() === INSIDE) return new Promise((ok) => spawn('/usr/bin/open', ['-a', 'Tailscale']).on('close', () => setTimeout(ok, 3000)));
  let sent = false;
  return run(['up', '--timeout=20s'], 25, (text) => { const m = /https:\/\/login\.tailscale\.com\/\S+/.exec(text); if (m && !sent) { sent = true; outside(m[0]); } });
}
module.exports = { look, open };
