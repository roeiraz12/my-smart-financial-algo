/* The only place that talks to the server. */

import * as busy from './busy.js';

export class ApiError extends Error {
  constructor(payload, status) {
    super(payload?.message || 'שגיאה לא צפויה');
    this.code = payload?.code || 'internal';
    this.hint = payload?.hint || null;
    this.detail = payload?.detail || null;
    this.file = payload?.file || null;
    this.traceId = payload?.trace_id || null;
    this.status = status;
  }
}

async function request(path, { method = 'GET', body, params, signal } = {}) {
  let url = path;
  if (params) {
    const qs = new URLSearchParams();
    for (const [key, value] of Object.entries(params)) {
      if (value !== null && value !== undefined && value !== '') qs.set(key, value);
    }
    const query = qs.toString();
    if (query) url += `?${query}`;
  }

  // Every write holds the busy lock for its whole round trip, which is the
  // window a double tap would otherwise duplicate.
  const mutating = method !== 'GET';
  if (mutating) busy.begin();
  let response;
  try {
    response = await fetch(url, {
      method,
      signal,
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      cache: 'no-store',
    });
  } catch (cause) {
    // Network-level failure. Most often this is not "no Wi-Fi" -- it is the
    // laptop having gone to sleep, which navigator.onLine reports as online.
    if (mutating) busy.end();
    const error = new ApiError({ code: 'offline', message: 'אין חיבור לשרת' }, 0);
    error.offline = true;
    throw error;
  }

  let text;
  try {
    text = await response.text();
  } finally {
    if (mutating) busy.end();
  }
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }
  if (!response.ok) throw new ApiError(payload?.error || payload, response.status);
  return payload;
}

export const api = {
  health: () => request('/api/health'),
  settings: () => request('/api/settings'),
  saveSettings: (patch) => request('/api/settings', { method: 'PUT', body: patch }),

  files: () => request('/api/files'),
  downloads: () => request('/api/files/downloads'),
  takeFromDownloads: (kind, name) =>
    request('/api/files/from-downloads', { method: 'POST', body: { kind, name } }),
  upload: async (file, kind) => {
    const form = new FormData();
    form.append('file', file);
    if (kind) form.append('kind', kind);
    busy.begin();
    let response;
    let payload;
    try {
      response = await fetch('/api/files/upload', { method: 'POST', body: form });
      payload = await response.json().catch(() => null);
    } finally {
      busy.end();
    }
    if (!response.ok) throw new ApiError(payload?.error || payload, response.status);
    return payload;
  },

  parse: (body = {}) => request('/api/parse', { method: 'POST', body }),
  cycles: () => request('/api/cycles'),
  setCycle: (key) => request('/api/cycle', { method: 'PUT', body: { key } }),

  transactions: (params) => request('/api/transactions', { params }),
  transaction: (id) => request(`/api/transactions/${encodeURIComponent(id)}`),

  assign: (body) => request('/api/decisions/assign', { method: 'POST', body }),
  ignore: (body) => request('/api/decisions/ignore', { method: 'POST', body }),
  split: (body) => request('/api/decisions/split', { method: 'POST', body }),
  splitGroup: (body) => request('/api/decisions/split-group', { method: 'POST', body }),
  unsplit: (id) =>
    request(`/api/decisions/split/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  clearDecision: (id, removeDictionaryRow = false) =>
    request(`/api/decisions/${encodeURIComponent(id)}`, {
      method: 'DELETE',
      params: { remove_dictionary_row: removeDictionaryRow ? 1 : 0 },
    }),

  getRange: () => request('/api/range'),
  setRange: (start, end) => request('/api/range', { method: 'PUT', body: { start, end } }),

  startRows: (start, end) => request('/api/start-rows', { params: { start, end } }),
  setStartRows: (anchors) => request('/api/start-rows', { method: 'PUT', body: anchors }),

  clearWindow: () => request('/api/range/decisions', { method: 'DELETE' }),

  setAmount: (txnId, amount) =>
    request(`/api/transactions/${encodeURIComponent(txnId)}/amount`, {
      method: 'PUT',
      body: { amount },
    }),

  finalize: () => request('/api/finalize'),
  setFinalAmount: (txnId, amount) =>
    request('/api/finalize/amount', { method: 'POST', body: { txn_id: txnId, amount } }),
  clearFinalAmount: (txnId) =>
    request(`/api/finalize/amount/${encodeURIComponent(txnId)}`, { method: 'DELETE' }),

  cash: () => request('/api/cash'),
  addCash: (body) => request('/api/cash', { method: 'POST', body }),
  deleteCash: (id) => request(`/api/cash/${encodeURIComponent(id)}`, { method: 'DELETE' }),

  decisionsByCycle: () => request('/api/decisions/by-cycle'),
  clearCycle: (key) =>
    request(`/api/cycle/${encodeURIComponent(key)}/decisions`, { method: 'DELETE' }),

  summary: (cycle) => request('/api/summary', { params: { cycle } }),
  reconcile: (cycle) => request('/api/reconcile', { params: { cycle } }),
  dictionary: (params) => request('/api/dictionary', { params }),
  addDictionary: (body) => request('/api/dictionary', { method: 'POST', body }),
  updateDictionary: (row, body) =>
    request(`/api/dictionary/${row}`, { method: 'PUT', body }),
  deleteDictionary: (row) => request(`/api/dictionary/${row}`, { method: 'DELETE' }),
  reloadDictionary: () => request('/api/dictionary/reload', { method: 'POST' }),
};
