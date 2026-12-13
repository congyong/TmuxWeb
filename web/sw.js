/* What a slow or dropped connection should not cost twice.
 *
 * 1. Versioned assets (/assets/…?v=<hash>): cache first. The version changes when the
 *    bytes do, so a stored copy is the file. A repeat visit loads the scripts and styles
 *    with no request at all, which is most of the page on a phone.
 * 2. The other static files listed below: network first, the stored copy only when the
 *    network fails, so a deploy is never masked by an old file.
 * 3. The console page and a share page: network first. When the network does not answer,
 *    the last page this browser was given opens instead, and the console paints what it
 *    saved locally while it keeps retrying. A page the server refuses (login, password,
 *    expired share) is never replaced by a stored one.
 * /api/ and /ws/ are never stored here.
 * Bump CACHE_NAME when these rules change. */
const CACHE_NAME = 'tmux-chat-shell-v3';
const PAGE_WAIT_MS = 6000;
const STATIC_PREFIXES = [
  '/assets/shell.', '/assets/settings.js', '/assets/app-icon',
  '/assets/xterm/', '/assets/mermaid/', '/assets/ansi_up.js', '/assets/marked.esm.js',
];
const isStatic = pathname =>
  pathname === '/manifest.webmanifest' || STATIC_PREFIXES.some(prefix => pathname.startsWith(prefix));
const isVersioned = url =>
  url.searchParams.has('v') && (url.pathname.startsWith('/assets/') || url.pathname.startsWith('/share-assets/'));
const isPage = url => url.pathname === '/' || /^\/share\/[^/]+$/.test(url.pathname);

self.addEventListener('install', event => event.waitUntil(self.skipWaiting()));
self.addEventListener('activate', event => event.waitUntil(
  caches.keys().then(keys => Promise.all(keys.filter(key => key !== CACHE_NAME).map(key => caches.delete(key))))
    .then(() => self.clients.claim())
));
// Signing out, or losing access, takes the stored pages with it.
self.addEventListener('message', event => {
  if (event.data !== 'forget-pages') return;
  event.waitUntil(caches.open(CACHE_NAME).then(async cache => {
    for (const request of await cache.keys()) {
      if (isPage(new URL(request.url))) await cache.delete(request);
    }
  }));
});

async function versioned(request, url) {
  const cache = await caches.open(CACHE_NAME);
  const stored = await cache.match(request);
  if (stored) return stored;
  const response = await fetch(request);
  if (response.ok) {
    // One version of a file is enough: drop the ones this replaces.
    for (const old of await cache.keys()) {
      const other = new URL(old.url);
      if (other.pathname === url.pathname && other.search !== url.search) cache.delete(old);
    }
    cache.put(request, response.clone()).catch(() => {});
  }
  return response;
}

async function networkFirst(request) {
  try {
    const response = await fetch(request);
    if (response.ok) {
      const cache = await caches.open(CACHE_NAME);
      cache.put(request, response.clone()).catch(() => {});
    }
    return response;
  } catch (error) {
    const cached = await caches.match(request);
    if (cached) return cached;
    throw error;
  }
}

async function page(request, url) {
  const cache = await caches.open(CACHE_NAME);
  const key = url.origin + url.pathname;              // one stored page per address, whatever the query
  const stored = await cache.match(key);
  const live = fetch(request).then(response => {
    // Only a page the server served as the console itself is worth keeping.
    if (response.ok && !response.redirected && response.headers.get('X-Console-Page')) {
      cache.put(key, response.clone()).catch(() => {});
    } else if (response.status < 500) {
      cache.delete(key);                                // the server now asks for a login or a password, or the share ended
    } else if (stored) {
      return stored;                                    // a gateway error is the network failing, not an answer
    }
    return response;
  });
  if (!stored) return live;
  const late = new Promise(resolve => setTimeout(resolve, PAGE_WAIT_MS, null));
  try {
    return await Promise.race([live, late]) || stored;
  } catch (error) {
    return stored;
  }
}

self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === 'navigate' && isPage(url)) {
    event.respondWith(page(request, url));
    return;
  }
  if (url.pathname.startsWith('/api/') || url.pathname.startsWith('/ws/') || url.pathname === '/' || url.pathname === '/login') {
    event.respondWith(fetch(request, {cache: 'no-store'}));
    return;
  }
  if (isVersioned(url)) event.respondWith(versioned(request, url));
  else if (isStatic(url.pathname)) event.respondWith(networkFirst(request));
});
