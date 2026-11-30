/* Service worker.
 *
 * This app CANNOT work offline: parsing xlsx/CSV and fuzzy matching happen in
 * Python on the server. So this worker does exactly three things:
 *   1. satisfy the installability precondition (Android needs a registered SW)
 *   2. load the app shell instantly, instead of a white screen while a sleepy
 *      laptop answers over Wi-Fi
 *   3. show a truthful offline page instead of the browser's dinosaur
 *
 * It is NOT a data store. Pretending otherwise would mean showing yesterday's
 * balance as if it were today's.
 */

const VERSION = 'v14';
const SHELL = `shell-${VERSION}`;

const PRECACHE = [
  '/',
  '/index.html',
  '/offline.html',
  '/manifest.webmanifest',
  '/css/tokens.css?v=14',
  '/css/base.css?v=14',
  '/css/components.css?v=14',
  '/js/main.js?v=14',
  '/js/store.js',
  '/js/api.js',
  '/js/router.js',
  '/js/dom.js',
  '/js/format.js',
  '/js/split.js',
  '/js/busy.js',
  '/js/toast.js',
  '/js/undo.js',
  '/js/views/load.js',
  '/js/views/range.js',
  '/js/views/cash.js',
  '/js/views/finalize.js',
  '/js/views/dictionary.js',
  '/js/views/review-queue.js',
  '/js/views/summary.js',
  '/js/views/category-detail.js',
  '/js/views/server-down.js',
  '/icons/icon.svg',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(SHELL).then((cache) =>
      Promise.all(
        // addAll is atomic: one 404 would abort the whole install, so each
        // asset is added individually and a missing optional one is tolerated.
        //
        // cache: 'reload' is essential. cache.add() performs an ordinary
        // fetch, which may be served from the browser's HTTP cache -- that
        // would bake a stale copy into the precache and make updates arrive
        // unpredictably or never.
        PRECACHE.map((url) =>
          fetch(new Request(url, { cache: 'reload' }))
            .then((response) => (response.ok ? cache.put(url, response) : null))
            .catch(() => {})
        )
      )
    )
  );
  // Deliberately NOT skipWaiting() here: an automatic reload mid-queue
  // vaporises twenty decisions. The page asks the user first.
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== SHELL).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('message', (event) => {
  if (event.data === 'skip-waiting') self.skipWaiting();
});

self.addEventListener('fetch', (event) => {
  const { request } = event;
  if (request.method !== 'GET') return;

  let url;
  try {
    url = new URL(request.url);
  } catch {
    return;
  }
  if (url.origin !== self.location.origin) return;

  // THE critical line: never intercept the API. Returning without calling
  // respondWith() makes this worker fully transparent for these requests, so
  // a stale financial figure can never be served from cache.
  if (url.pathname.startsWith('/api/')) return;
  if (url.pathname === '/sw.js') return;

  // Navigations: network first, so a changed index.html is never stale, with
  // the cached shell and then the offline page as fallbacks.
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request)
        .then((response) => {
          const copy = response.clone();
          caches.open(SHELL).then((cache) => cache.put('/index.html', copy));
          return response;
        })
        .catch(() =>
          caches
            .match('/index.html')
            .then((hit) => hit || caches.match('/offline.html'))
            .then((hit) => hit || new Response('אין חיבור', { status: 503 }))
        )
    );
    return;
  }

  // Static shell assets: NETWORK FIRST, cache only as the offline fallback.
  //
  // Cache-first and even stale-while-revalidate are wrong here. SWR serves the
  // previous copy and refreshes behind it, so every code change takes two
  // loads to appear -- and a JS module graph makes that worse, because an
  // entry file can arrive new while its imports are still a version behind,
  // leaving the app running a mix of the two.
  //
  // The trade is easy: this app cannot work offline at all (parsing and
  // matching happen on the server), so saving a few milliseconds on a LAN is
  // worth far less than always running the code that is actually deployed.
  // The cache still does its two real jobs: installability, and something to
  // show when the server is unreachable.
  event.respondWith(
    fetch(request)
      .then((response) => {
        if (response.ok && response.type === 'basic') {
          const copy = response.clone();
          caches.open(SHELL).then((cache) => cache.put(request, copy));
        }
        return response;
      })
      .catch(() =>
        caches
          .match(request)
          .then((hit) => hit || new Response('', { status: 504 }))
      )
  );
});
