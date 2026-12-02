// Service worker: Web Push (push + notification click) and an offline app
// shell, so the shopping list opens in a shop without reception
// (PLANNING.md R4; the data side lives in src/services/apiCache.js and
// src/services/shoppingOutbox.js).
//
// Caching rules -- deliberately small, hand-written (no Workbox):
// - Page loads (navigations): network first, so a deploy is picked up right
//   away; the last good index.html only when the network fails.
// - /assets/*: Vite's hashed build files never change under the same name,
//   so cache first. Capped, oldest dropped first, so old builds don't pile up.
// - API, media, admin, static (Django) requests are never touched here --
//   API answers carry the user's token and are handled per user in the app.
// Bump SHELL_CACHE to drop everything cached by older versions of this file.

const SHELL_CACHE = 'husehold-shell-v1';
const MAX_ASSETS = 400;
const NEVER_CACHE = ['/api/', '/media/', '/admin', '/static/'];

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k.startsWith('husehold-') && k !== SHELL_CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

async function trimAssets(cache) {
  const keys = (await cache.keys()).filter((req) => new URL(req.url).pathname.startsWith('/assets/'));
  await Promise.all(keys.slice(0, Math.max(0, keys.length - MAX_ASSETS)).map((req) => cache.delete(req)));
}

async function networkFirstPage(request) {
  const cache = await caches.open(SHELL_CACHE);
  try {
    const response = await fetch(request);
    // Every app route is served index.html, so one cached copy covers them all.
    if (response.ok && (response.headers.get('content-type') || '').includes('text/html')) {
      cache.put('/index.html', response.clone());
    }
    return response;
  } catch (error) {
    const cached = await cache.match('/index.html');
    if (cached) return cached;
    throw error;
  }
}

async function cacheFirstAsset(request) {
  const cache = await caches.open(SHELL_CACHE);
  const cached = await cache.match(request);
  if (cached) return cached;
  const response = await fetch(request);
  if (response.ok) {
    await cache.put(request, response.clone());
    trimAssets(cache);
  }
  return response;
}

// Icons, manifest, favicons: answer from cache when there is one, refresh in the background.
async function staleWhileRevalidate(request) {
  const cache = await caches.open(SHELL_CACHE);
  const cached = await cache.match(request);
  const network = fetch(request)
    .then((response) => {
      if (response.ok) cache.put(request, response.clone());
      return response;
    })
    .catch(() => cached);
  return cached || network;
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (NEVER_CACHE.some((prefix) => url.pathname.startsWith(prefix))) return;

  if (request.mode === 'navigate') {
    event.respondWith(networkFirstPage(request));
  } else if (url.pathname.startsWith('/assets/')) {
    event.respondWith(cacheFirstAsset(request));
  } else if (/^\/[^/]+\.(png|ico|svg|webmanifest)$/.test(url.pathname)) {
    // Only the fixed root files (icons, manifest) -- never Vite's dev-server
    // modules (/src/..., /@vite/...), which must always come fresh.
    event.respondWith(staleWhileRevalidate(request));
  }
});

self.addEventListener('push', (event) => {
  let payload = { title: 'HUSEHOLD', body: '' };
  if (event.data) {
    try {
      payload = event.data.json();
    } catch {
      payload.body = event.data.text();
    }
  }
  event.waitUntil(
    self.registration.showNotification(payload.title || 'HUSEHOLD', {
      body: payload.body || '',
      icon: '/favicon-32x32.png',
      badge: '/favicon-32x32.png',
    })
  );
});

self.addEventListener('notificationclick', (event) => {
  event.notification.close();
  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((clientList) => {
      for (const client of clientList) {
        if ('focus' in client) return client.focus();
      }
      if (self.clients.openWindow) return self.clients.openWindow('/');
    })
  );
});
