// AI2 service worker: shows push notifications and opens the reply when tapped. No offline caching.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));

self.addEventListener('push', event => {
  let data = {};
  try { data = event.data ? event.data.json() : {}; } catch { data = { body: event.data && event.data.text() }; }
  const title = data.title || 'AI2';
  event.waitUntil(self.registration.showNotification(title, {
    body: data.body || 'New reply',
    tag: data.tag || 'ai2',
    renotify: true,
    data: { url: data.url || './' },
  }));
});

self.addEventListener('notificationclick', event => {
  event.notification.close();
  const url = new URL(event.notification.data?.url || './', self.registration.scope).href;
  event.waitUntil((async () => {
    const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    for (const w of wins) {
      if (w.url.startsWith(self.registration.scope)) {
        w.postMessage({ open: url });
        return w.focus();
      }
    }
    return self.clients.openWindow(url);
  })());
});
