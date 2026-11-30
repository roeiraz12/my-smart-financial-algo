/* Wiring: router -> view module -> one render into #view. */

import { api } from './api.js';
import { isBusy } from './busy.js';
import { get, poke, prefs, session, set, subscribe } from './store.js';
import { dispatch, navigate, route, setNotFound, start } from './router.js';
import { errorToast, toast } from './toast.js';
import { fullDate } from './format.js';
import * as undo from './undo.js';

import * as loadView from './views/load.js';
import * as rangeView from './views/range.js';
import * as finalizeView from './views/finalize.js';
import * as cashView from './views/cash.js';
import * as dictView from './views/dictionary.js';
import * as queueView from './views/review-queue.js';
import * as summaryView from './views/summary.js';
import * as detailView from './views/category-detail.js';
import * as downView from './views/server-down.js';

const viewEl = document.getElementById('view');
const bottomEl = document.getElementById('bottom');
const titleEl = document.getElementById('title');
const backEl = document.getElementById('nav-back');
const actionEl = document.getElementById('topbar-action');

const VIEWS = {
  '/load': { module: loadView, title: 'טעינת קבצים', back: null },
  '/range': { module: rangeView, title: 'טווח התאריכים', back: '/load' },
  '/queue': { module: queueView, title: 'תור סיווג', back: '/range' },
  '/finalize': { module: finalizeView, title: 'סגירת החודש', back: '/queue' },
  '/cash': { module: cashView, title: 'מזומן', back: '/finalize' },
  '/summary': { module: summaryView, title: 'סיכום', back: '/cash' },
  '/summary/:category': { module: detailView, title: 'פירוט קטגוריה', back: '/summary' },
  '/income': { module: detailView, title: 'הכנסות', back: '/summary' },
  '/dictionary': { module: dictView, title: 'עריכת המילון', back: '/load' },
  '/server-down': { module: downView, title: 'אין חיבור', back: null },
};

const mounted = new WeakSet();
const mountedBottom = new WeakSet();

function renderNow() {
  const state = get();
  const config = VIEWS[state.route] || VIEWS['/load'];
  const module = config.module;

  viewEl.innerHTML = module.render(state);
  if (!mounted.has(module)) {
    module.mount?.(viewEl);
    mounted.add(module);
  }

  const bottomHtml = module.bottom?.(state) || '';
  bottomEl.innerHTML = bottomHtml;
  if (bottomHtml && module.mountBottom && !mountedBottom.has(module)) {
    module.mountBottom(bottomEl);
    mountedBottom.add(module);
  }
  viewEl.classList.toggle('has-bottom', Boolean(bottomHtml));

  const showsWindow = !['/load', '/range', '/dictionary', '/server-down'].includes(state.route);
  const window = state.range;
  titleEl.innerHTML =
    `${config.title}` +
    (showsWindow && window?.start
      ? `<div class="sub num">${fullDate(window.start)} – ${fullDate(window.end)}</div>`
      : '');

  backEl.hidden = !config.back;
  backEl.onclick = () => navigate(config.back);

  actionEl.innerHTML = module.topbarAction?.(state) || '';

  if (state.updateReady) {
    actionEl.insertAdjacentHTML(
      'afterbegin',
      '<button class="btn btn-sm" id="do-update">גרסה חדשה · רענן</button>'
    );
  }
}

/* Coalesce bursts of set() into one paint.
 *
 * A microtask, not requestAnimationFrame: rAF is paused while the tab is
 * hidden, so a page that loads in a backgrounded tab -- or while the phone
 * screen is off -- would never paint its first frame. A microtask always
 * runs and still collapses a burst of set() calls into one render. */
let queued = false;
function scheduleRender() {
  if (queued) return;
  queued = true;
  queueMicrotask(() => {
    queued = false;
    renderNow();
  });
}
subscribe(scheduleRender);

/* Every route needs the app parsed first; a fresh phone landing on #/summary
 * should not see an error, it should just load. */
async function ensureParsed() {
  const state = get();
  if (state.parsed) return true;
  try {
    const parsed = await api.parse({});
    set({
      parsed,
      cycles: parsed.cycles,
      cycle: parsed.selected_cycle,
      categories: parsed.categories,
      categoryOrder: parsed.category_order || parsed.categories,
      deferredCategory: parsed.deferred_category || null,
      warnings: parsed.warnings || [],
    });
    if (!get().range) {
      try {
        set({ range: await api.getRange() });
      } catch {
        /* The header simply omits the window if this fails. */
      }
    }
    return true;
  } catch (error) {
    if (error.offline) {
      set({ serverDown: true });
      navigate('/server-down', { replace: true });
      return false;
    }
    set({ loadError: error });
    navigate('/load', { replace: true });
    await loadView.refresh();
    errorToast(error);
    return false;
  }
}

function guard(fn) {
  return async (context) => {
    try {
      await fn(context);
    } catch (error) {
      if (error.offline) {
        set({ serverDown: true });
        navigate('/server-down', { replace: true });
        return;
      }
      errorToast(error);
      set({});
    }
  };
}

route('/load', guard(async () => {
  set({ route: '/load' });
  await loadView.refresh();
}));

route('/range', guard(async () => {
  set({ route: '/range' });
  if (!(await ensureParsed())) return;
  await rangeView.refresh();
}));

route('/finalize', guard(async () => {
  set({ route: '/finalize' });
  if (!(await ensureParsed())) return;
  await finalizeView.refresh();
}));

route('/cash', guard(async () => {
  set({ route: '/cash' });
  if (!(await ensureParsed())) return;
  await cashView.refresh();
}));

route('/dictionary', guard(async () => {
  set({ route: '/dictionary' });
  if (!(await ensureParsed())) return;
  await dictView.refresh();
}));

route('/queue', guard(async () => {
  set({ route: '/queue' });
  if (!(await ensureParsed())) return;
  undo.load();
  // Restore this sitting's progress so a reload mid-queue does not reset the bar.
  set({ qDone: Number(session.get('qDone', 0)) || 0 });
  await queueView.refresh(get());
}));

route('/summary', guard(async () => {
  set({ route: '/summary' });
  if (!(await ensureParsed())) return;
  await summaryView.refresh(get());
}));

route('/summary/:category', guard(async ({ params }) => {
  set({ route: '/summary/:category' });
  if (!(await ensureParsed())) return;
  await detailView.refresh(get(), { category: params.category });
}));

route('/income', guard(async () => {
  set({ route: '/income' });
  if (!(await ensureParsed())) return;
  await detailView.refresh(get(), { income: true });
}));

route('/server-down', () => set({ route: '/server-down' }));
setNotFound(() => navigate('/load', { replace: true }));

// --- global listeners ------------------------------------------------------

/* Swallow taps that land while a write is in flight, before any view's
 * handler sees them. The second tap of a double tap is the one that added a
 * cash row twice and overwrote the pre-wipe backup; blocking it here means no
 * individual handler has to remember to guard itself. */
for (const surface of [viewEl, bottomEl]) {
  for (const kind of ['click', 'change']) {
    surface.addEventListener(
      kind,
      (event) => {
        if (!isBusy()) return;
        event.stopImmediatePropagation();
        event.preventDefault();
      },
      true
    );
  }
}

document.getElementById('bottom').addEventListener('click', (event) => {
  if (event.target.closest('#do-parse')) return loadView.doParse();
  if (event.target.closest('#do-rescan')) return loadView.refresh();
  if (event.target.closest('#to-summary')) return navigate('/summary');
  if (event.target.closest('#to-finalize')) return navigate('/finalize');
});

actionEl.addEventListener('click', (event) => {
  if (event.target.closest('#do-update')) {
    navigator.serviceWorker?.getRegistration().then((reg) => {
      reg?.waiting?.postMessage('skip-waiting');
      location.reload();
    });
  }
});
queueView.mountTopbar(actionEl);

document.addEventListener('keydown', (event) => queueView.keydown(event, viewEl));

/* Health-ping when the tab comes back, because the laptop sleeping looks
 * exactly like everything being fine from the phone's point of view. */
document.addEventListener('visibilitychange', async () => {
  if (document.visibilityState !== 'visible') return;
  try {
    await api.health();
    if (get().serverDown) {
      set({ serverDown: false });
      dispatch();
    }
  } catch {
    set({ serverDown: true });
    navigate('/server-down');
  }
});

window.addEventListener('offline', () =>
  toast('אין חיבור לשרת — הנתונים עשויים להיות לא מעודכנים', { ms: 0, bad: true })
);

// --- service worker --------------------------------------------------------

/* Guard on the correct check, not a hostname sniff. On plain LAN HTTP this
 * is false, registration is skipped, and the app still works fully -- it
 * simply is not installable. */
if ('serviceWorker' in navigator && window.isSecureContext) {
  window.addEventListener('load', () => {
    navigator.serviceWorker
      .register('/sw.js')
      .then((reg) => {
        reg.addEventListener('updatefound', () => {
          const worker = reg.installing;
          worker?.addEventListener('statechange', () => {
            // Never auto-reload: it would vaporise a queue in progress.
            if (worker.state === 'installed' && navigator.serviceWorker.controller) {
              set({ updateReady: true });
            }
          });
        });
      })
      .catch(() => {});
  });
}

start();
