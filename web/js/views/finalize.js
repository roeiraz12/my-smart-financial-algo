/* #/finalize -- the two things a statement cannot tell you, asked once.
 *
 * Shown after the queue is empty and before the cash screen, because both
 * questions here are about rows that already have a category:
 *
 *   1. A RESERVED card transaction ('עסקה בקליטה'). The fuel pump holds a
 *      round ₪300 and settles the real figure days later, so for a נסיעות
 *      row the number in the file is not money that was spent. The user
 *      types the final amount and the provisional one is discarded.
 *   2. A REFUND (a negative amount in the card file). It is not income, and
 *      asking "which category is this ₪-49?" inside the review queue reads
 *      as a purchase and invites the wrong answer. Here it is plainly a
 *      refund, and the only question is which category it comes back off.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { dayMonth, money } from '../format.js';
import { navigate } from '../router.js';
import { get, poke, set } from '../store.js';
import { errorToast, toast } from '../toast.js';

export function render(state) {
  const data = state.finalize;
  if (!data) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  const { pending = [], refunds = [] } = data;
  if (!pending.length && !refunds.length) {
    return `
      <div class="stack center" style="padding-block:30px">
        <div style="font-size:38px">✓</div>
        <h2>אין מה לסגור החודש</h2>
        <p class="muted">לא נמצאו עסקאות בקליטה ולא זיכויים בטווח הזה.</p>
      </div>`;
  }

  return `
    <div class="stack">
      <p class="muted">
        שתי שאלות שהקבצים לא יכולים לענות עליהן. אחריהן נמשיך למזומן ולסיכום.
      </p>
      ${pending.length ? pendingSection(state, pending) : ''}
      ${refunds.length ? refundSection(state, refunds) : ''}
    </div>`;
}

/* Reserved amounts, and only in the categories where the reserved figure is
   actually misleading -- נסיעות today. A shop that holds the price of what
   you bought needs no correction, and listing those rows turned one real
   question into a list to read. The set lives in FINAL_AMOUNT_CATEGORIES. */
function pendingSection(state, items) {
  const drafts = state.finalDrafts || {};
  return `
    <div class="card">
      <div class="card-title">עסקאות בקליטה</div>
      <p class="faint" style="margin-block-start:4px">
        עסקאות נסיעות שהכרטיס תפס להן מסגרת ועוד לא חויבו. הסכום בקובץ הוא
        המסגרת, לא מה שתדלקת בפועל.
      </p>
      ${items
        .map((item) => {
          const draft = drafts[item.id];
          const value = draft === undefined ? '' : draft;
          return `
          <div class="fin-row ${item.needs_amount ? 'is-blocking' : ''}">
            <div class="spread">
              <div class="txn-main">
                <div class="txn-desc">${bdi(item.description)}</div>
                <div class="txn-meta">
                  <span class="num">${esc(dayMonth(item.date))}</span>
                  ${item.card ? ` · ${bdi(item.card)}` : ''}
                  ${item.category ? ` · ${esc(item.category)}` : ''}
                </div>
              </div>
              <div class="txn-amount num">${money(item.amount)}</div>
            </div>
            ${
              item.amount_overridden
                ? `<div class="row" style="margin-block-start:8px">
                     <span class="chip chip-ok">סכום סופי נקבע</span>
                     <button class="btn btn-sm" data-undo-amount="${esc(item.id)}">החזר לסכום מהקובץ</button>
                   </div>`
                : `<div class="row" style="margin-block-start:8px;gap:8px">
                     <input class="split-amount num" type="number" inputmode="decimal" step="1" min="0"
                            data-final="${esc(item.id)}" value="${esc(value)}"
                            placeholder="סכום סופי" aria-label="הסכום הסופי שחויב">
                     <button class="btn btn-md" data-save-amount="${esc(item.id)}"
                             ${Number(value) > 0 ? '' : 'disabled'}>עדכן</button>
                   </div>
                   ${
                     item.needs_amount
                       ? '<div class="fin-need">נדרש סכום סופי לפני המשך</div>'
                       : ''
                   }`
            }
          </div>`;
        })
        .join('')}
    </div>`;
}

/* Refunds. A select, not a queue card: the amount is already known and the
   only open question is where it comes back off. */
function refundSection(state, items) {
  const categories = state.categories || [];
  return `
    <div class="card">
      <div class="card-title">זיכויים</div>
      <p class="faint" style="margin-block-start:4px">
        כסף שחזר מכרטיס האשראי. הוא לא נספר כהכנסה — הוא מתקזז מהקטגוריה שתבחר.
      </p>
      ${items
        .map(
          (item) => `
        <div class="fin-row ${item.needs_category ? 'is-blocking' : ''} ${
            item.ignored ? 'is-ignored' : ''
          }">
          <div class="spread">
            <div class="txn-main">
              <div class="txn-desc">${bdi(item.description)}</div>
              <div class="txn-meta">
                <span class="num">${esc(dayMonth(item.date))}</span>
                ${item.card ? ` · ${bdi(item.card)}` : ''}
              </div>
            </div>
            <div class="txn-amount num" style="color:var(--income)">${money(item.amount)}</div>
          </div>
          <div class="row" style="margin-block-start:8px;gap:8px">
            <select class="select-chip" data-refund-cat="${esc(item.id)}"
                    style="flex:1;max-width:none" aria-label="קטגוריה לזיכוי">
              <option value="">— מאיזו קטגוריה לקזז —</option>
              ${categories
                .map(
                  (c) =>
                    `<option value="${esc(c)}" ${c === item.category ? 'selected' : ''}>${esc(c)}</option>`
                )
                .join('')}
            </select>
            <button class="btn btn-sm" data-ignore-refund="${esc(item.id)}">התעלם</button>
          </div>
        </div>`
        )
        .join('')}
    </div>`;
}

export function bottom(state) {
  const blocking = state.finalize?.blocking ?? 0;
  return `
    <div class="bottombar">
      <button class="btn btn-primary" id="fin-go" ${blocking ? 'disabled' : ''}>
        ${blocking ? `נותרו ${blocking} שדות למלא` : 'המשך להזנת מזומן'}
      </button>
    </div>`;
}

export async function refresh() {
  set({ finalize: await api.finalize(), finalDrafts: {} });
}

export function mountBottom(el) {
  el.addEventListener('click', (event) => {
    if (event.target.closest('#fin-go')) navigate('/cash');
  });
}

export function mount(root) {
  root.addEventListener('input', (event) => {
    const field = event.target.closest('[data-final]');
    if (!field) return;
    // Keep the draft without re-rendering, or the field blurs mid-typing.
    poke({ finalDrafts: { ...(get().finalDrafts || {}), [field.dataset.final]: field.value } });
    const save = root.querySelector(`[data-save-amount="${CSS.escape(field.dataset.final)}"]`);
    if (save) save.disabled = !(Number(field.value) > 0);
  });

  root.addEventListener('change', async (event) => {
    const select = event.target.closest('[data-refund-cat]');
    if (!select || !select.value) return;
    try {
      await api.assign({ txn_ids: [select.dataset.refundCat], category: select.value });
      await refresh();
      toast(`הזיכוי יתקזז מ-${select.value}`);
    } catch (error) {
      errorToast(error);
    }
  });

  root.addEventListener('click', async (event) => {
    const save = event.target.closest('[data-save-amount]');
    if (save) {
      const id = save.dataset.saveAmount;
      const amount = Number((get().finalDrafts || {})[id]);
      if (!(amount > 0)) return toast('הזן סכום', { bad: true });
      try {
        await api.setFinalAmount(id, amount);
        await refresh();
        toast('הסכום הסופי נשמר');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const undoBtn = event.target.closest('[data-undo-amount]');
    if (undoBtn) {
      try {
        await api.clearFinalAmount(undoBtn.dataset.undoAmount);
        await refresh();
        toast('הוחזר הסכום מהקובץ');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const ignoreBtn = event.target.closest('[data-ignore-refund]');
    if (ignoreBtn) {
      try {
        await api.ignore({ txn_ids: [ignoreBtn.dataset.ignoreRefund] });
        await refresh();
        toast('הזיכוי הוחרג');
      } catch (error) {
        errorToast(error);
      }
    }
  });
}
