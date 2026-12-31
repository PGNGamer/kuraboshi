// Kuraboshi on a phone's Home Screen: shows alerts. Keeps no copies of anything.
'use strict';
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));

// The message itself is empty, so ask the server what happened. When it can't be
// reached, say that something did.
self.addEventListener('push', (e) => e.waitUntil((async () => {
  let text = 'Something needs a look. Open Kuraboshi to see what.';
  try {
    const stop = new AbortController();
    setTimeout(() => stop.abort(), 8000);
    const { last } = await (await fetch('/api/alerts', { signal: stop.signal })).json();
    const { items } = await (await fetch('/api/alerts?after=' + Math.max(0, last - 5), { signal: stop.signal })).json();
    const newest = items[items.length - 1];
    if (newest && Date.now() / 1000 - newest.at < 3600) text = newest.text;
  } catch (ex) { /* the server is off, or out of reach */ }
  await self.registration.showNotification('Kuraboshi', { body: text, icon: '/icon-192.png', tag: 'kuraboshi' });
})()));

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const open = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    if (open.length) return open[0].focus();
    return self.clients.openWindow('/');
  })());
});
