/* One mutable store, one direction of data flow.
 *
 * Views are pure (state) => html. Re-render is root.innerHTML = render(state).
 * At a few dozen rows this is sub-millisecond and removes every stale-DOM bug class.
 *
 * HARD RULE: no financial data in localStorage or sessionStorage. Ids,
 * indices and preferences only -- never an amount, never a merchant name.
 * localStorage persists indefinitely and is readable by any script on the
 * origin, which is not where a bank history belongs on a shared phone.
 */

const PREFS_KEY = 'budget.prefs.v1';
const SESSION_KEY = 'budget.session.v1';

const state = {
  route: null,
  params: {},
  loading: false,
  error: null,
  serverDown: false,
  updateReady: false,
  secureContext: window.isSecureContext,

  files: null,
  downloads: null,
  pickerFor: null,
  parsed: null,
  range: null,
  rangeDraft: null,
  rangePreview: null,
  startRows: null,
  startDraft: null,
  startOpen: {},
  startView: {},
  finalize: null,
  finalDrafts: {},
  cash: null,
  cashDraft: null,
  dict: null,
  dictQuery: '',
  dictAdding: false,
  cycles: [],
  cycle: null,
  storedByCycle: null,
  wipePending: false,
  categories: [],
  deferredCategory: null,
  settings: null,
  warnings: [],

  queue: [],
  qIndex: 0,
  qDone: 0,
  qCategory: '',
  splitParts: null,
  splitTarget: null,
  splitMode: null,

  summary: null,
  ignoredList: null,
  ledger: null,
  ledgerFilter: 'all',
  ledgerCollapsed: {},
  detailSplit: null,
  amountEdit: null,
  manualDraft: null,
};

const subscribers = new Set();

export function get() {
  return state;
}

export function set(patch) {
  Object.assign(state, patch);
  for (const fn of subscribers) fn(state);
}

/* Mutate without re-rendering, for values read on the next render anyway. */
export function poke(patch) {
  Object.assign(state, patch);
}

export function subscribe(fn) {
  subscribers.add(fn);
  return () => subscribers.delete(fn);
}

function safeRead(storage, key) {
  try {
    const raw = storage.getItem(key);
    return raw ? JSON.parse(raw) : {};
  } catch {
    // Private windows, cleared site data and blocked storage all land here.
    return {};
  }
}

function safeWrite(storage, key, value) {
  try {
    storage.setItem(key, JSON.stringify(value));
  } catch {
    /* Storage is a convenience here; the app must work without it. */
  }
}

export const prefs = {
  all: () => safeRead(localStorage, PREFS_KEY),
  get(key, fallback = null) {
    const value = safeRead(localStorage, PREFS_KEY)[key];
    return value === undefined ? fallback : value;
  },
  set(key, value) {
    const current = safeRead(localStorage, PREFS_KEY);
    current[key] = value;
    safeWrite(localStorage, PREFS_KEY, current);
  },
};

export const session = {
  all: () => safeRead(sessionStorage, SESSION_KEY),
  get(key, fallback = null) {
    const value = safeRead(sessionStorage, SESSION_KEY)[key];
    return value === undefined ? fallback : value;
  },
  set(key, value) {
    const current = safeRead(sessionStorage, SESSION_KEY);
    current[key] = value;
    safeWrite(sessionStorage, SESSION_KEY, current);
  },
};
