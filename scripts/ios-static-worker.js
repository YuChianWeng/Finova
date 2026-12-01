/* App shell only. Generated FILES and SHELL_CACHE prefix this file. */
const SCOPE = '/finance/';
const NAV = new Set([SCOPE, `${SCOPE}new`, `${SCOPE}accounts`, `${SCOPE}transactions`, `${SCOPE}reports`, `${SCOPE}settings`, `${SCOPE}settings/trash`, `${SCOPE}settings/categories`, `${SCOPE}settings/tags`, `${SCOPE}settings/templates`, `${SCOPE}settings/accounts`, `${SCOPE}settings/accounts/opening`, `${SCOPE}settings/accounts/tools`, `${SCOPE}settings/accounts/cleanup`, `${SCOPE}reconcile`]);
const DOC = `${SCOPE}index.html`;
let cleanup;
function cleanOldCaches() {
  return cleanup ??= (async () => {
    const legacy = new Set(['finova-v1-app', 'finova-v1-api']);
    const names = await caches.keys();
    await Promise.all(names.filter((n) => n !== SHELL_CACHE && (legacy.has(n) || /^finova-ios-shell-[a-f0-9]{64}$/.test(n))).map((n) => caches.delete(n)));
  })();
}
self.addEventListener('message', (event) => {
  if (event.data === 'finova-static-only-v1') event.waitUntil(cleanOldCaches().then(() => event.ports[0]?.postMessage('finova-static-only-v1')));
});
self.addEventListener('install', (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(SHELL_CACHE);
    try {
      // Fetch only build artifacts, with no auth cookies and exact expected bytes.
      await cache.addAll(Object.entries(FILES).map(([path, integrity]) => new Request(new URL(path, self.location.origin), {
        integrity, credentials: 'omit', cache: 'reload', redirect: 'error',
      })));
    } catch (error) { await caches.delete(SHELL_CACHE); throw error; }
    await self.skipWaiting();
  })());
});
self.addEventListener('activate', (event) => {
  event.waitUntil((async () => {
    await cleanOldCaches();
    await self.clients.claim();
  })());
});
self.addEventListener('fetch', (event) => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  const file = req.mode === 'navigate' && NAV.has(url.pathname) ? DOC :
    !url.search && Object.hasOwn(FILES, url.pathname) ? url.pathname : null;
  if (!file) return; // incl. API/auth, unknown paths, cross-origin, and non-build assets
  event.respondWith(caches.open(SHELL_CACHE).then(async (c) => (await c.match(file)) ?? fetch(req)));
});
