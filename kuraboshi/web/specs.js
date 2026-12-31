// What the server is made of, and how warm and busy it is right now.
'use strict';

const forLong = (s) => { const d = Math.floor(s / 86400), h = Math.floor(s / 3600) % 24, m = Math.floor(s / 60) % 60;
  const say = (n, w) => n + ' ' + w + (n === 1 ? '' : 's');
  return d ? say(d, 'day') + (h ? ' and ' + say(h, 'hour') : '') : h ? say(h, 'hour') + (m ? ' and ' + say(m, 'minute') : '') : say(Math.max(1, m), 'minute'); };
// Memory is counted in steps of 1024, unlike drives, so 32 GB says 32 GB here.
const gib = (n) => { const g = n / 1024 ** 3; return (g >= 100 || Math.abs(g - Math.round(g)) < 0.05 ? Math.round(g) : g.toFixed(1)) + ' GB'; };
const speedOf = (mbit) => (mbit >= 1000 ? mbit / 1000 + ' Gbit' : mbit + ' Mbit') + ' a second';

async function specsPage() {
  const page = $('div', { class: 'stack' });
  const draw = (s) => {
    const all = [...s.temps, ...s.drives.map((d) => ({ name: d.name, detail: d.model, temp: d.temp, limit: d.limit, state: d.state }))];
    const bad = all.filter((t) => t.state === 'hot').concat(all.filter((t) => t.state === 'warm'))[0];
    const used = s.memory_use;
    const row = (name, ...lines) => { const what = lines.flat().filter(Boolean); return what.length > 0 && $('tr', {}, $('th', { scope: 'row' }, name), $('td', {}, what.map((l) => $('div', {}, l)))); };
    const meter = (parts) => $('div', { class: 'bar tallbar' }, parts.map(([share, color]) => $('i', { style: `width:${Math.max(0, Math.min(100, 100 * share))}%;background:${color}` })));
    const same = {};                     // four equal modules are one line
    for (const m of s.memory) { const k = [gib(m.size), m.type, m.speed && m.speed + ' MT/s', m.maker].filter(Boolean).join(' '); (same[k] = same[k] || []).push(m.slot); }
    const kinds = {};
    for (const d of s.drives) { const k = d.model + (d.size ? ', ' + size(d.size) : ''); kinds[k] = (kinds[k] || 0) + 1; }
    page.replaceChildren(...[
      $('div', {}, $('h1', {}, !bad ? 'System' : bad.name + (bad.state === 'hot' ? ' is too hot' : ' is getting warm')),
        $('p', { class: 'muted' }, 'On for ' + forLong(s.uptime) + '. Updates by itself every few seconds.')),
      $('div', { class: 'disks heats' }, all.map((t) => $('div', { class: 'disk ' + t.state },
        $('span', { class: 'muted' }, t.name),
        $('span', { class: 't' }, t.temp == null ? '–' : t.temp + '°'),
        $('div', { class: 'bar' }, $('i', { style: 'width:' + (t.temp == null ? 0 : Math.min(100, Math.max(4, 100 * (t.temp - 20) / (t.limit - 20)))) + '%' })),
        $('span', { class: 'small muted' }, t.temp == null ? 'Not reported' : 'Too hot from ' + t.limit + '°'),
        t.highest != null && $('span', { class: 'small muted' }, 'Highest ' + t.highest + '°, ' + when(t.highest_at)),
        t.detail && $('span', { class: 'small muted', style: 'overflow-wrap: anywhere' }, t.detail)))),
      !s.temps.length && $('p', { class: 'practice' }, 'This server doesn\'t share any temperatures besides its drives.'),
      $('div', { class: 'halves' },
        $('div', { class: 'card stack' }, $('h2', {}, 'Processor'), $('b', { class: 'big' }, s.load == null ? '–' : s.load + '%'), meter([[(s.load || 0) / 100, 'var(--accent)']]),
          $('p', { class: 'small muted' }, 'Busy right now' + (s.ghz ? ', fastest core at ' + s.ghz.toFixed(1) + ' GHz' : ''))),
        $('div', { class: 'card stack' }, $('h2', {}, 'Memory'), $('b', { class: 'big' }, gib(used.used)), meter([[used.used / used.total, 'var(--accent)'], [used.cache / used.total, '#57799F']]),
          $('p', { class: 'small muted' }, 'In use, of ' + gib(used.total) + (used.cache > 1e8 ? '. Another ' + gib(used.cache) + ' makes the storage faster, and is given back when it is needed.' : '.')))),
      $('div', { class: 'card stack' }, $('h2', {}, 'Fans'), s.fans.length
        ? $('table', { class: 'facts' }, $('tbody', {}, s.fans.map((f) => row(f.name, f.rpm.toLocaleString() + ' turns a minute'))))
        : $('p', { class: 'muted' }, 'This motherboard doesn\'t share its fan speeds with Kuraboshi. That doesn\'t mean they stand still. The motherboard still controls them.')),
      $('div', { class: 'card stack' }, $('h2', {}, 'Parts'), $('table', { class: 'facts' }, $('tbody', {}, [
        row('Processor', s.cpu.name, s.cpu.cores + (s.cpu.cores === 1 ? ' core, ' : ' cores, ') + s.cpu.threads + ' threads' + (s.cpu.max_ghz ? ', up to ' + s.cpu.max_ghz + ' GHz' : '')),
        row('Memory', Object.keys(same).length ? Object.entries(same).map(([k, slots]) => (slots.length > 1 ? slots.length + ' × ' : '') + k) : gib(used.total)),
        row('Motherboard', s.board, s.bios && 'BIOS ' + s.bios),
        row('Graphics', s.graphics),
        row('Drives', Object.entries(kinds).map(([k, n]) => (n > 1 ? n + ' × ' : '') + k)),
        row('Drive controller', s.controllers),
        row('Network', s.network.map((n) => (n.name || (n.wifi ? 'Wi-Fi' : 'Network port')) + ': ' + (n.up ? 'connected' + (n.mbit ? ', ' + speedOf(n.mbit) : '') : 'not connected'))),
        row('System', s.system, s.kernel && 'Linux ' + s.kernel)]))),
    ].filter(Boolean));
  };
  draw(await api('GET', '/api/specs'));
  const again = async () => {
    if (!page.isConnected) return;          // another page is open
    if (!document.hidden) try { draw(await api('GET', '/api/specs')); } catch (ex) { /* the next one may work */ }
    setTimeout(again, 4000);
  };
  setTimeout(again, 1500);
  return [noticeBar(), page].filter(Boolean);
}
