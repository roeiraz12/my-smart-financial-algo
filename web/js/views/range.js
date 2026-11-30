/* #/range -- choose this month's window by hand.
 *
 * Replaces the automatic 15th-to-15th picker. The dates are seeded with the
 * latest 15-to-15 window because that is the usual cycle, but nothing is
 * locked to it. Once a window is chosen every screen is filtered to it, so a
 * neighbouring month's transactions can never appear beside this month's.
 */

import { api } from '../api.js';
import { esc } from '../dom.js';
import { fullDate, money } from '../format.js';
import { navigate } from '../router.js';
import { get, set } from '../store.js';
import { errorToast, toast } from '../toast.js';
import * as undo from '../undo.js';

const MONTHS = [
  'ינואר', 'פברואר', 'מרץ', 'אפריל', 'מאי', 'יוני',
  'יולי', 'אוגוסט', 'ספטמבר', 'אוקטובר', 'נובמבר', 'דצמבר',
];

/* The month a window belongs to: the one holding most of its days, so a
 * 15/09–14/10 window reads as September rather than as either edge. */
export function windowTitle(startIso, endIso) {
  if (!startIso || !endIso) return '';
  const start = new Date(`${startIso}T00:00:00`);
  const end = new Date(`${endIso}T00:00:00`);
  const mid = new Date((start.getTime() + end.getTime()) / 2);
  const name = MONTHS[mid.getMonth()];
  return `${name} ${mid.getFullYear()}`;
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

export function render(state) {
  const r = state.range;
  if (!r) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  const draft = state.rangeDraft || { start: r.start, end: r.end };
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
          : `<div class="banner banner-info">עדיין לא סווגו נתונים — זה החודש הראשון.</div>`
      }

      <div class="card">
        <div class="card-title" style="margin-block-end:10px">טווח התאריכים</div>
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

      ${
        state.rangePreview
          ? `<div class="card pad-sm">
               <div class="spread">
                 <span class="muted">תנועות בטווח</span>
                 <span class="num">${state.rangePreview.total}</span>
               </div>
               <div class="spread" style="margin-block-start:4px">
                 <span class="muted">ממתינות לסיווג</span>
                 <span class="num">${state.rangePreview.review_groups}</span>
               </div>
             </div>`
          : ''
      }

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
  const draft = state.rangeDraft || state.range || {};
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
  set({ range, rangeDraft: { start: range.start, end: range.end }, rangePreview: null });
}

export function mountBottom(el) {
  el.addEventListener('click', (event) => {
    if (event.target.closest('#range-go')) applyRange();
  });
}

export function mount(root) {
  root.addEventListener('change', (event) => {
    if (event.target.id !== 'range-start' && event.target.id !== 'range-end') return;
    const draft = {
      start: root.querySelector('#range-start').value,
      end: root.querySelector('#range-end').value,
    };
    set({ rangeDraft: draft, rangePreview: null });
  });

  root.addEventListener('click', async (event) => {
    if (event.target.closest('#wipe-start')) return set({ wipePending: true });
    if (event.target.closest('#wipe-cancel')) return set({ wipePending: false });
    if (event.target.closest('#wipe-confirm')) {
      try {
        const result = await api.clearWindow();
        await api.parse({});
        const range = await api.getRange();
        set({
          wipePending: false,
          range,
          rangeDraft: { start: range.start, end: range.end },
          rangePreview: null,
          queue: [],
          qIndex: 0,
          qDone: 0,
          summary: null,
          ignoredList: null,
          detail: null,
          cash: null,
          finalize: null,
        });
        sessionStorage.removeItem('budget.session.v1');
        undo.clear();
        const d = result.deleted;
        const n = d.assign + d.ignore + d.splits + d.cash + (d.amounts || 0);
        toast(`נמחקו ${n} רשומות — אפשר למיין מחדש`, { ms: 3500 });
      } catch (error) {
        set({ wipePending: false });
        errorToast(error);
      }
      return;
    }

    const shift = event.target.closest('[data-shift]');
    if (shift) {
      const delta = Number(shift.dataset.shift);
      const draft = get().rangeDraft || get().range;
      set({
        rangeDraft: { start: shiftMonth(draft.start, delta), end: shiftMonth(draft.end, delta) },
        rangePreview: null,
      });
      return;
    }

    if (event.target.closest('#range-go')) applyRange();
  });
}

async function applyRange() {
  const draft = get().rangeDraft || get().range;
  try {
    const result = await api.setRange(draft.start, draft.end);
    set({
      range: { ...get().range, ...draft, chosen: true },
      rangePreview: result.counts,
      // The window changed, so anything already fetched is about to be wrong.
      queue: [],
      qIndex: 0,
      qDone: 0,
      summary: null,
      ignoredList: null,
      detail: null,
    });
    sessionStorage.removeItem('budget.session.v1');
    navigate(result.counts.review > 0 ? '/queue' : '/finalize');
  } catch (error) {
    errorToast(error);
  }
}
