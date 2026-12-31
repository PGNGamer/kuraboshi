// Virtual machines: make a PC out of nothing, and try an operating system on it.
'use strict';

const START_WORDS = { uefi: 'New PCs (UEFI)', secure: 'New PCs with Secure Boot', bios: 'Old PCs (BIOS)' };
const vmState = (m) => $('span', { class: 'pill' + (m.state === 'on' ? ' on' : m.state === 'failed' ? ' bad' : '') }, { on: 'On', stopping: 'Turning off', failed: 'Stopped by a problem', off: 'Off' }[m.state]);
const vmDo = (id, action, text) => act(() => api('POST', '/api/machines/' + id + '/power', { action }), text);
function vmOpen(id) { S.vm = id; go('machine'); }
const vmDisk = (gb) => gb + ' GB disk';
const vmBase = (p) => p.split('/').pop();

async function vmTurnOn() {
  const { machines } = await api('GET', '/api/remote');
  if (machines.state === 'installing') S.timer = setInterval(async () => {
    try { if ((await api('GET', '/api/remote')).machines.state !== 'installing') { await refreshStorage(); render(); } } catch (e) { /* it starts again when it is done */ }
  }, 4000);
  return [$('h1', {}, 'Machines'), noticeBar(), $('div', { class: 'card stack', style: 'max-width: 680px' },
    $('p', {}, 'Make virtual PCs on this server and try an operating system on them, such as your own, before it goes on a real PC. You see and use their screen right here.'),
    machines.state === 'failed' && $('p', { class: 'error', role: 'alert' }, 'It didn\'t work: ' + machines.error),
    machines.state === 'installing' ? $('p', { class: 'muted', role: 'status' }, 'Setting up. This takes a few minutes, and this page is away for a moment at the end.')
      : S.state.me.level === 'owner' ? $('button', { class: 'btn blue', style: 'align-self: flex-start', onclick: () => act(() => api('POST', '/api/remote', { action: 'machines-on' })) }, 'Turn on machines')
        : $('p', { class: 'muted' }, 'The owner can turn this on here.'))];
}

async function vmList() {
  if (!S.state.machines) return vmTurnOn();
  const { machines, fast, left } = await api('GET', '/api/machines');
  const pictures = machines.map((m) => {
    if (m.state !== 'on') return $('div', { class: 'vmpic' }, 'Off');
    const img = $('img', { class: 'vmpic', alt: 'The screen of ' + m.name });
    fetch('/api/machines/' + m.id + '/picture').then((r) => r.ok && r.blob()).then((b) => { if (b) { img.src = URL.createObjectURL(b); img.onload = () => URL.revokeObjectURL(img.src); } }).catch(() => {});
    return img;
  });
  return [
    $('div', { class: 'row' }, $('div', { class: 'grow' }, $('h1', {}, 'Machines'), $('p', { class: 'muted' }, left + ' GB of memory is free for machines.')),
      $('button', { class: 'btn blue', onclick: () => go('machinenew') }, 'New machine')),
    noticeBar(),
    !fast && $('p', { class: 'practice' }, 'Machines are very slow right now, because the processor\'s virtualization is off. Turn it on in the server\'s BIOS: SVM Mode on AMD, or Intel Virtualization Technology.'),
    machines.length ? $('div', { class: 'servers' }, machines.map((m, i) => $('div', { class: 'card stack' },
      $('button', { class: 'vmpicbtn', 'aria-label': 'Open ' + m.name, onclick: () => vmOpen(m.id) }, pictures[i]),
      $('div', { class: 'row', style: 'flex-wrap: nowrap' }, $('div', { class: 'grow' }, $('button', { class: 'namelink', style: 'padding: 0; font: 600 18px var(--display)', onclick: () => vmOpen(m.id) }, m.name),
        $('div', { class: 'small muted' }, START_WORDS[m.start] + ', ' + m.memory + ' GB' + (m.iso_path ? ', ' + vmBase(m.iso_path) : ''))), vmState(m)),
      $('div', { class: 'row' }, m.state === 'on' ? $('button', { class: 'btn', onclick: () => vmOpen(m.id) }, 'See its screen')
        : $('button', { class: 'btn blue', onclick: async () => { try { await api('POST', '/api/machines/' + m.id + '/power', { action: 'on' }); vmOpen(m.id); } catch (ex) { fail(ex); } } }, 'Turn on')))))
      : $('div', { class: 'card stack' }, $('h2', {}, 'No machines yet'), $('p', { class: 'muted' }, 'Put your .iso file in one of the drives, for example Nokaze, then choose New machine.'))];
}

function vmForm(b, images, limits, made, save, button) {
  const err = $('p', { class: 'error', role: 'alert', hidden: true });
  const text = (key, label, extra) => { const i = $('input', { type: 'text', value: String(b[key]), oninput: () => { b[key] = extra && extra.inputMode ? Math.round(Number(i.value)) || 0 : i.value; }, ...extra }); return $('label', { class: 'field' }, $('span', {}, label), i); };
  const chosen = b.iso_drive ? b.iso_drive + '/' + b.iso_path : '';
  const list = images.map((i) => [i.drive + '/' + i.path, i.path + ' (' + i.drive_name + ', ' + size(i.size) + ', ' + when(i.at) + ')']);
  if (chosen && !list.some((x) => x[0] === chosen)) list.unshift([chosen, b.iso_path + ' (not there any more)']);
  const tick = (key, label) => { const i = $('input', { type: 'checkbox', checked: b[key], onchange: () => { b[key] = i.checked; } }); return $('label', { class: 'row', style: 'min-height: 44px; flex-wrap: nowrap' }, i, $('span', {}, label)); };
  const go_ = $('button', { class: 'btn blue', type: 'submit', style: 'align-self: flex-start' }, button);
  return $('form', { class: 'card stack', style: 'max-width: 680px', onsubmit: async (e) => {
    e.preventDefault(); go_.disabled = true;
    try { await save(b); } catch (ex) { go_.disabled = false; err.hidden = false; err.textContent = ex.message; }
  } }, text('name', 'Name', { required: true, maxLength: 40 }),
  pick('Disc image (.iso or .img in one of your drives)', [['', 'None'], ...list], chosen, (x) => { const at = x.indexOf('/'); b.iso_drive = x ? x.slice(0, at) : null; b.iso_path = x ? x.slice(at + 1) : null; }),
  pick('Put the image in as', [['usb', 'A USB stick'], ['dvd', 'A DVD']], b.iso_as, (x) => { b.iso_as = x; }),
  tick('iso_first', 'Start from the image. Turn this off once the system is installed.'),
  pick('Acts like', Object.entries(START_WORDS), b.start, (x) => { b.start = x; }),
  pick('Disk is connected as', [['sata', 'SATA, works with everything'], ['nvme', 'NVMe, like newer PCs (not for old PCs)']], b.disk, (x) => { b.disk = x; }),
  !made && text('size', 'Disk size in GB. It only takes up what is really used.', { inputMode: 'numeric' }),
  text('memory', 'Memory in GB (' + limits.left + ' free now)', { inputMode: 'numeric' }), text('cpus', 'Processor threads (this server has ' + limits.cpus + ')', { inputMode: 'numeric' }),
  tick('network', 'Connect it to the internet'), err, go_);
}

async function vmNew() {
  const [{ images }, limits] = await Promise.all([api('GET', '/api/machines/images'), api('GET', '/api/machines')]);
  const first = images[0];
  const b = { name: '', start: 'uefi', cpus: Math.min(4, limits.cpus), memory: Math.max(1, Math.min(4, limits.left)), size: 40, disk: 'sata', network: true, iso_drive: first ? first.drive : null, iso_path: first ? first.path : null, iso_as: 'usb', iso_first: true };
  return [$('button', { class: 'btn link', style: 'align-self: flex-start', onclick: () => go('machines') }, 'Back to machines'), $('h1', {}, 'New machine'), noticeBar(),
    !images.length && $('p', { class: 'practice' }, 'There is no .iso or .img file in your drives yet. Upload one on the Files page, or copy it over from your PC.'),
    vmForm(b, images, limits, false, async (x) => { const m = await api('POST', '/api/machines', x); await api('POST', '/api/machines/' + m.id + '/power', { action: 'on' }).catch((ex) => { S.warn = ex.message; }); S.vm = m.id; S.page = 'machine'; S.notice = S.warn ? { text: S.warn, bad: true } : null; S.warn = null; render(); }, 'Make it and turn it on')];
}

async function vmPage() {
  const all = await api('GET', '/api/machines');
  const m = all.machines.find((x) => x.id === S.vm);
  if (!m) { S.page = 'machines'; return vmList(); }
  const base = '/api/machines/' + m.id;
  const off = m.state === 'off' || m.state === 'failed';
  const head = [$('button', { class: 'btn link', style: 'align-self: flex-start', onclick: () => go('machines') }, 'Back to machines'),
    $('div', { class: 'row' }, $('div', { class: 'grow' }, $('h1', { style: 'font-size: 28px' }, m.name), $('span', { class: 'muted' }, START_WORDS[m.start] + ', ' + m.cpus + ' threads, ' + m.memory + ' GB, ' + vmDisk(m.size))), vmState(m)), noticeBar(),
    m.state === 'failed' && $('p', { class: 'error', role: 'alert' }, 'It stopped by itself with a problem. Turn it on to try again.')];
  // When it turns itself off, or on, show that.
  S.timer = setInterval(async () => { try { const now = (await api('GET', '/api/machines')).machines.find((x) => x.id === m.id); if (!now || now.state !== m.state) render(); } catch (e) { /* next time */ } }, 3000);
  if (!off) return [...head, vmScreen(m)];
  const { images } = await api('GET', '/api/machines/images');
  const b = { name: m.name, start: m.start, cpus: m.cpus, memory: m.memory, disk: m.disk, network: m.network, iso_drive: m.iso_drive, iso_path: m.iso_path, iso_as: m.iso_as, iso_first: m.iso_first };
  const name = $('input', { type: 'text', maxLength: 40, placeholder: 'For example, Fresh install', 'aria-label': 'Name for the checkpoint' });
  return [...head,
    $('div', { class: 'row' }, $('button', { class: 'btn blue', onclick: () => vmDo(m.id, 'on') }, 'Turn on'), $('span', { class: 'small muted' }, m.iso_path && m.iso_first ? 'Starts from ' + vmBase(m.iso_path) + '. A newer build under the same name is used by itself.' : 'Starts from its own disk.')),
    $('div', { class: 'two' }, $('div', { class: 'stack' }, $('h2', {}, 'What it is made of'), vmForm(b, images, all, true, async (x) => { await api('PUT', base, x); S.notice = { text: 'Saved.' }; render(); }, 'Save')),
      $('div', { class: 'stack' },
        $('div', { class: 'card stack' }, $('h2', {}, 'Checkpoints'), $('p', { class: 'small muted' }, 'Remember the machine exactly as it is now, and go back as often as you like.'), name,
          $('button', { class: 'btn', style: 'align-self: flex-start', onclick: () => act(() => api('POST', base + '/points', { text: name.value }), 'Checkpoint made.') }, 'Make a checkpoint'),
          m.points.map((p) => $('div', { class: 'row' }, $('span', { class: 'grow' }, $('b', {}, p.name), $('br'), $('span', { class: 'small muted' }, when(p.at))),
            twoStep('Go back', 'Yes, go back to it', () => act(() => api('POST', base + '/points/' + p.id), m.name + ' is back at ' + p.name + '.'), 'btn'),
            twoStep('Delete', 'Yes, delete', () => act(() => api('DELETE', base + '/points/' + p.id), 'Checkpoint deleted.'), 'btn link')))),
        $('div', { class: 'card stack' }, $('h2', {}, 'Start over'), $('p', { class: 'small muted' }, 'Empties the disk (' + size(m.used) + ' used) and forgets its checkpoints, to try the install again like on a new PC.'),
          twoStep('Empty the disk', 'Yes, empty it', () => act(() => api('POST', base + '/empty'), 'The disk is empty.'), 'btn'),
          twoStep('Delete this machine', 'Yes, delete it', async () => { try { await api('DELETE', base); S.vm = null; S.page = 'machines'; S.notice = { text: m.name + ' was deleted.' }; render(); } catch (ex) { fail(ex); } }))))];
}

function vmScreen(m) {
  const place = $('div', { class: 'vmscreen', tabIndex: 0, 'aria-label': 'The screen of ' + m.name });
  const note = $('p', { class: 'small muted', role: 'status' }, 'Connecting to the screen.');
  let rfb = null, tries = 0;
  const connect = async () => {
    if (!place.isConnected && tries) return;
    tries += 1;
    try {
      const { default: RFB } = await import('/novnc/core/rfb.js');
      if (!place.isConnected) return;
      place.replaceChildren();
      rfb = new RFB(place, (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/api/machines/' + m.id + '/screen', { shared: true });
      rfb.scaleViewport = true;
      rfb.background = '#0C0D10';
      rfb.addEventListener('connect', () => { note.textContent = 'Click the screen to type into it.'; });
      rfb.addEventListener('disconnect', () => { note.textContent = 'The screen is away for a moment.'; setTimeout(connect, 1500); });
    } catch (e) { note.textContent = 'The screen couldn\'t be opened: ' + e.message; }
  };
  setTimeout(connect);
  // Leaving the page hangs up.
  new MutationObserver((_, watch) => { if (!place.isConnected && tries) { watch.disconnect(); if (rfb) { try { rfb.disconnect(); } catch (e) { /* already gone */ } } } }).observe(root, { childList: true, subtree: true });
  const full = () => (document.fullscreenElement ? document.exitFullscreen() : place.requestFullscreen()).catch(() => {});
  return $('div', { class: 'stack' }, place,
    $('div', { class: 'row' }, $('button', { class: 'btn', onclick: () => vmDo(m.id, 'off', 'The power button was pressed. The system in it decides how fast it turns off.') }, 'Press the power button'),
      twoStep('Reset', 'Yes, reset it', () => act(() => api('POST', '/api/machines/' + m.id + '/power', { action: 'reset' })), 'btn'), twoStep('Cut the power', 'Yes, cut it', () => vmDo(m.id, 'cut'), 'btn'),
      $('button', { class: 'btn', onclick: () => rfb && rfb.sendCtrlAltDel() }, 'Ctrl Alt Del'), $('button', { class: 'btn', onclick: full }, 'Full screen')), note);
}
