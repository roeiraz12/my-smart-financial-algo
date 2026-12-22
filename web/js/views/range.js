/* #/range -- which month we are working on.
 *
 * One screen for one question. The dates frame the month; the start rows say
 * where exactly it begins, because around the 14th-16th the same days carry
 * the tail of one month and the head of the next and only the person who
 * spent the money knows which transaction opens it.
 *
 * These were two screens. They were always one question, and splitting it
 * cost a whole step in a flow the user was trying to shorten. The row picker
 * sits collapsed to one line per file -- in most months it is a proposal to
 * confirm, not a decision to make.
 *
 * Nothing here is stored until the button at the bottom: the picker previews
 * a window through query parameters, so nudging a date cannot quietly store a
 * range or throw away an anchor.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { SOURCE_HE, dayMonth, fullDate, money } from '../format.js';
import { navigate } from '../router.js';
import { get, set } from '../store.js';
import { errorToast, toast } from '../toast.js';
import * as undo from '../undo.js';

const MONTHS = [
  'ינואר', 'פברואר', 'מרץ', 'אפריל', 'מאי', 'יוני',
  'יולי', 'אוגוסט', 'ספטמבר', 'אוקטובר', 'נובמבר', 'דצמבר',
];

const EDGES = ['start', 'end'];
const EDGE_HE = { start: 'מתחיל', end: 'מסתיים' };
const STATUS_HE = {
  start: {
    unknown: 'בחר מאיזו תנועה מתחיל החודש.',
    proposed: 'לפי החודש שעבר, כאן מתחיל החודש הזה.',
    stale: 'השורה שבה נעצר החודש שעבר לא נמצאת בייצוא החדש — בחר מחדש.',
  },
  end: {
    unknown: 'בחר באיזו תנועה נגמר החודש.',
    proposed: 'זו התנועה האחרונה שהתאריכים כוללים כרגע.',
    stale: 'בחר באיזו תנועה נגמר החודש.',
  },
};

/* The month a window belongs to: the one holding most of its days, so a
 * 15/09–14/10 window reads as September rather than as either edge. */
export function windowTitle(startIso, endIso) {
  if (!startIso || !endIso) return '';
  const start = new Date(`${startIso}T00:00:00`);
  const end = new Date(`${endIso}T00:00:00`);
  const mid = new Date((start.getTime() + end.getTime()) / 2);
  return `${MONTHS[mid.getMonth()]} ${mid.getFullYear()}`;
}

/* Formatted from the LOCAL date parts, never through toISOString().
 *
 * `new Date('2026-10-15T00:00:00')` is local midnight; in Israel that is
 * 21:00 or 22:00 UTC the day before, so toISOString() handed back the 14th.
 * Every tap on חודש הבא/קודם lost a day, and after one tap 15/10–14/11
 * became 14/11–13/12 -- the 14th counted in two different months. */
function isoLocal(d) {
  const month = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${d.getFullYear()}-${month}-${day}`;
}

function shiftMonth(iso, delta) {
  const [y, m, day] = iso.split('-').map(Number);
  // Day-of-month first, so 31/01 + 1 cannot roll through to 03/03.
  const d = new Date(y, m - 1 + delta, 1);
  const lastDay = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate();
  d.setDate(Math.min(day, lastDay));
  return isoLocal(d);
}

function draftOf(state) {
  return state.rangeDraft || { start: state.range?.start, end: state.range?.end };
}

/* What the picker holds before the user touches it, and where it opens.
 *
 * Both come from the server: the stored choice if this window has one, then
 * the proposal, then the row the dates themselves pick. Confirming without
 * touching anything therefore reproduces exactly what the dates alone would
 * have done.
 */
function seedAnchors(data) {
  const draft = {};
  const view = {};
  for (const s of data.sources) {
    draft[s.source] = {};
    for (const edge of EDGES) {
      if (!s[edge]) continue;
      draft[s.source][edge] = s[edge].selected || null;
      view[`${s.source}:${edge}`] = s[edge].index || 0;
    }
  }
  return { draft, view };
}

function rowById(source, id) {
  return (source.rows || []).find((r) => r.id === id) || null;
}

function pickedLabel(source, picked) {
  const item = rowById(source, picked);
  return item ? `${dayMonth(item.date)} · ${item.description}` : 'לא נבחרה תנועה';
}

/* Three adjacent transactions, and arrows to walk the file.
 *
 * Not the 14th-16th band alone: that only decides where this opens. A
 * boundary does not always fall on the day you expect, and the arrows are
 * what make every row reachable instead of only the ones we guessed at. */
const WINDOW = 3;

function edgeRows(source, edge, picked, centre) {
  const rows = source.rows || [];
  const half = Math.floor(WINDOW / 2);
  const first = Math.max(0, Math.min(centre - half, rows.length - WINDOW));
  const shown = rows.slice(Math.max(first, 0), Math.max(first, 0) + WINDOW);
  const atStart = first <= 0;
  const atEnd = first + WINDOW >= rows.length;

  return `
    <div class="pager">
      <button class="pager-btn" data-page="${esc(source.source)}:${esc(edge)}:-1"
              ${atStart ? 'disabled' : ''} aria-label="שורות מוקדמות יותר">‹</button>
      <div class="pager-rows">
        ${shown
          .map(
            (item) => `
          <button class="startrow ${item.id === picked ? 'is-picked' : ''}"
                  data-pick="${esc(source.source)}" data-edge="${esc(edge)}" data-id="${esc(item.id)}"
                  aria-pressed="${item.id === picked}">
            <span class="startrow-mark" aria-hidden="true">${item.id === picked ? '●' : '○'}</span>
            <span class="startrow-main">
              <span class="startrow-desc">${bdi(item.description)}</span>
              <span class="startrow-meta">
                <span class="num">${esc(dayMonth(item.date))}</span>
                ${item.card ? ` · ${bdi(item.card)}` : ''}
                ${item.in_window ? '' : ' · <span class="out-of-range">מחוץ לטווח</span>'}
              </span>
            </span>
            <span class="startrow-amount num">${money(item.amount)}</span>
          </button>`
          )
          .join('')}
      </div>
      <button class="pager-btn" data-page="${esc(source.source)}:${esc(edge)}:1"
              ${atEnd ? 'disabled' : ''} aria-label="שורות מאוחרות יותר">›</button>
    </div>`;
}

function startSection(state) {
  const data = state.startRows;
  if (!data) return '<div class="card"><div class="spinner" role="status" aria-label="טוען"></div></div>';

  const draft = state.startDraft || {};
  const open = state.startOpen || {};
  const view = state.startView || {};
  const usable = data.sources.filter((s) => (s.rows || []).length);
  if (!usable.length) {
    return `
      <div class="card">
        <div class="card-title">ומאיפה עד איפה</div>
        <p class="faint" style="margin-block-start:6px">אין תנועות בקבצים לטווח הזה.</p>
      </div>`;
  }

  return `
    <div class="card">
      <div class="card-title">ומאיפה עד איפה</div>
      <p class="faint" style="margin-block-start:4px">
        התנועות שתבחר הן הראשונה והאחרונה של החודש. מה שמחוץ להן לא ייספר,
        גם אם התאריך בטווח. החיצים מדפדפים בקובץ.
      </p>
      ${usable
        .map(
          (source) => `
        <div class="startfile">
          <div class="startfile-name">${esc(SOURCE_HE[source.source] || source.source)}</div>
          ${EDGES.filter((edge) => source[edge])
            .map((edge) => {
              const info = source[edge];
              const picked = draft[source.source]?.[edge] ?? null;
              const key = `${source.source}:${edge}`;
              const isOpen = Boolean(open[key]);
              const centre = view[key] ?? info.index ?? 0;
              return `
              <div class="startedge">
                <div class="startfile-head">
                  <div class="startfile-text">
                    <span class="startedge-label">${EDGE_HE[edge]}</span>
                    <span class="startfile-now">${esc(pickedLabel(source, picked))}</span>
                  </div>
                  <button class="btn btn-sm" data-start-toggle="${esc(key)}">
                    ${isOpen ? 'סגור' : 'שנה'}
                  </button>
                </div>
                ${
                  info.chosen_missing && !isOpen
                    ? '<div class="startfile-note">הבחירה הקודמת כבר לא קיימת בקובץ.</div>'
                    : ''
                }
                ${
                  isOpen
                    ? `<div class="startfile-note">${esc(STATUS_HE[edge][info.status] || STATUS_HE[edge].unknown)}</div>
                       ${edgeRows(source, edge, picked, centre)}`
                    : ''
                }
              </div>`;
            })
            .join('')}
        </div>`
        )
        .join('')}
    </div>`;
}

export function render(state) {
  const r = state.range;
  if (!r) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  const draft = draftOf(state);
  const title = windowTitle(draft.start, draft.end);
  const bounds = r.data_bounds || {};

  return `
    <div class="stack">
      <div class="month-hero">
        <div class="month-label">החודש שנעבוד עליו</div>
        <div class="month-name">${esc(title)}</div>
        <div class="month-span num">${esc(fullDate(draft.start))} – ${esc(fullDate(draft.end))}</div>
      </div>

      ${
        r.last_filled
          ? `<div class="banner banner-info">
               כבר מילאת נתונים עד <strong class="num">${esc(fullDate(r.last_filled))}</strong>.
             </div>`
          : '<div class="banner banner-info">עדיין לא סווגו נתונים — זה החודש הראשון.</div>'
      }

      <div class="card">
        <div class="range-row">
          <label class="range-field">
            <span class="faint">מתאריך</span>
            <input type="date" id="range-start" value="${esc(draft.start)}"
                   ${bounds.min ? `min="${esc(bounds.min)}"` : ''}
                   ${bounds.max ? `max="${esc(bounds.max)}"` : ''}>
          </label>
          <label class="range-field">
            <span class="faint">עד תאריך</span>
            <input type="date" id="range-end" value="${esc(draft.end)}"
                   ${bounds.min ? `min="${esc(bounds.min)}"` : ''}
                   ${bounds.max ? `max="${esc(bounds.max)}"` : ''}>
          </label>
        </div>
        <div class="row wrap" style="margin-block-start:10px;gap:8px">
          <button class="btn btn-sm" data-shift="-1">◂ חודש קודם</button>
          <button class="btn btn-sm" data-shift="1">חודש הבא ▸</button>
        </div>
        ${
          bounds.min
            ? `<div class="faint" style="margin-block-start:8px">
                 הנתונים בקבצים: <span class="num">${esc(fullDate(bounds.min))}</span> –
                 <span class="num">${esc(fullDate(bounds.max))}</span>
               </div>`
            : ''
        }
      </div>

      ${startSection(state)}
      ${wipeSection(state, title)}
    </div>`;
}

/* Wiping a month cannot be undone from here, so it sits behind a closed
 * <details> rather than next to the button you came to press, and it takes a
 * second tap with the exact cost stated in between. */
function wipeSection(state, title) {
  const stored = state.range?.stored;
  if (!stored) return '';
  const total =
    stored.assign + stored.ignore + stored.splits + stored.cash + (stored.amounts || 0);

  if (!total) {
    return `
      <details class="card">
        <summary class="card-title">מחיקת החודש</summary>
        <p class="muted" style="margin-block-start:8px">אין נתונים שמורים לחודש הזה.</p>
      </details>`;
  }

  return `
    <details class="card" ${state.wipePending ? 'open' : ''}>
      <summary class="card-title">מחיקת החודש</summary>
      <div class="recon" style="margin-block-start:10px">
        <span>סיווגים</span><span class="num">${stored.assign}</span>
        <span>התעלמויות</span><span class="num">${stored.ignore}</span>
        <span>חלוקות</span><span class="num">${stored.splits}</span>
        <span>רשומות מזומן</span><span class="num">${stored.cash}</span>
        <span>סכומים סופיים</span><span class="num">${stored.amounts || 0}</span>
      </div>
      <p class="muted" style="margin-block-start:10px">
        מוחק את כל מה שסיווגת בטווח הזה — תצטרך למיין מחדש.
        הקבצים ו-<code>מילון.xlsx</code> לא נוגעים.
      </p>
      ${
        state.wipePending
          ? `<div class="banner banner-bad" style="margin-block-start:10px">
               <div><strong>למחוק את ${esc(title)}?</strong></div>
               <div style="margin-block-start:4px">
                 יימחקו <span class="num">${total}</span> רשומות, והאפליקציה תשכח את
                 המפתחות שנלמדו מהן. גיבוי נשמר אוטומטית.
               </div>
               <div class="actions-secondary">
                 <button class="btn btn-md btn-danger" id="wipe-confirm">כן, מחק הכול</button>
                 <button class="btn btn-md btn-ghost" id="wipe-cancel">ביטול</button>
               </div>
             </div>`
          : `<button class="btn btn-danger" id="wipe-start" style="margin-block-start:10px">
               מחק את נתוני החודש
             </button>`
      }
    </details>`;
}

export function bottom(state) {
  const draft = draftOf(state);
  const valid = draft.start && draft.end && draft.start <= draft.end;
  return `
    <div class="bottombar">
      <button class="btn btn-primary" id="range-go" ${valid ? '' : 'disabled'}>
        ${valid ? 'התחל סיווג' : 'טווח לא תקין'}
      </button>
    </div>`;
}

export async function refresh() {
  const range = await api.getRange();
  set({ range, rangeDraft: { start: range.start, end: range.end }, startRows: null });
  await loadStartRows({ start: range.start, end: range.end });
}

/* Preview the picker for a window that is only typed, not stored. */
async function loadStartRows(draft) {
  if (!draft.start || !draft.end || draft.start > draft.end) return;
  try {
    const startRows = await api.startRows(draft.start, draft.end);
    const seeded = seedAnchors(startRows);
    set({ startRows, startDraft: seeded.draft, startView: seeded.view });
  } catch (error) {
    set({ startRows: { sources: [] } });
    errorToast(error);
  }
}

function setDraft(draft) {
  set({ rangeDraft: draft, startRows: null, startOpen: {}, startView: {} });
  loadStartRows(draft);
}

export function mountBottom(el) {
  el.addEventListener('click', (event) => {
    if (event.target.closest('#range-go')) applyAll();
  });
}

export function mount(root) {
  root.addEventListener('change', (event) => {
    if (event.target.id !== 'range-start' && event.target.id !== 'range-end') return;
    setDraft({
      start: root.querySelector('#range-start').value,
      end: root.querySelector('#range-end').value,
    });
  });

  root.addEventListener('click', async (event) => {
    const toggle = event.target.closest('[data-start-toggle]');
    if (toggle) {
      const key = toggle.dataset.startToggle;
      const open = { ...(get().startOpen || {}) };
      open[key] = !open[key];
      return set({ startOpen: open });
    }

    const page = event.target.closest('[data-page]');
    if (page) {
      const [source, edge, step] = page.dataset.page.split(':');
      const key = `${source}:${edge}`;
      const rows = (get().startRows?.sources || []).find((s) => s.source === source)?.rows || [];
      const current = get().startView?.[key] ?? 0;
      const next = Math.max(0, Math.min(current + Number(step), rows.length - 1));
      return set({ startView: { ...(get().startView || {}), [key]: next } });
    }

    const pick = event.target.closest('[data-pick]');
    if (pick) {
      const { pick: source, edge } = pick.dataset;
      const draft = { ...(get().startDraft || {}) };
      draft[source] = { ...(draft[source] || {}), [edge]: pick.dataset.id || null };
      return set({ startDraft: draft });
    }

    const shift = event.target.closest('[data-shift]');
    if (shift) {
      const draft = draftOf(get());
      return setDraft({
        start: shiftMonth(draft.start, Number(shift.dataset.shift)),
        end: shiftMonth(draft.end, Number(shift.dataset.shift)),
      });
    }

    if (event.target.closest('#wipe-start')) return set({ wipePending: true });
    if (event.target.closest('#wipe-cancel')) return set({ wipePending: false });
    if (event.target.closest('#wipe-confirm')) {
      try {
        const result = await api.clearWindow();
        await api.parse({});
        set({ wipePending: false, queue: [], qIndex: 0, qDone: 0, summary: null,
              ignoredList: null, detail: null, cash: null, finalize: null });
        sessionStorage.removeItem('budget.session.v1');
        undo.clear();
        await refresh();
        const d = result.deleted;
        const n = d.assign + d.ignore + d.splits + d.cash + (d.amounts || 0);
        toast(`נמחקו ${n} רשומות — אפשר למיין מחדש`, { ms: 3500 });
      } catch (error) {
        set({ wipePending: false });
        errorToast(error);
      }
    }
  });
}

/* One button, both answers: the window, then the row each file starts on. */
async function applyAll() {
  const draft = draftOf(get());
  try {
    await api.setRange(draft.start, draft.end);
    const result = await api.setStartRows(get().startDraft || {});
    set({
      range: { ...get().range, ...draft, chosen: true },
      // The window just changed shape, so anything already fetched is stale.
      queue: [], qIndex: 0, qDone: 0, summary: null, ignoredList: null, detail: null,
    });
    sessionStorage.removeItem('budget.session.v1');
    navigate(result.counts.review > 0 ? '/queue' : '/finalize');
  } catch (error) {
    errorToast(error);
  }
}
