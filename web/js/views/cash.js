/* #/cash -- money that never reached a statement.
 *
 * Sits between the review queue and the summary: by this point every imported
 * transaction has a category, so the only thing still missing from the
 * month's real total is cash.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { dayMonth, money } from '../format.js';
import { navigate } from '../router.js';
import { get, set } from '../store.js';
import { errorToast, toast } from '../toast.js';

function blankDraft(state) {
  return {
    date: state.range?.end || new Date().toISOString().slice(0, 10),
    description: '',
    amount: '',
    category: '',
    direction: 'debit',
  };
}

export function render(state) {
  const data = state.cash;
  if (!data) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  const draft = state.cashDraft || blankDraft(state);
  const categories = state.categories || [];
  const isIncome = draft.direction === 'credit';
  // Income needs no category; an uncategorised expense would sit in the
  // leftovers bucket and hold the dashboard shut.
  const ready = Number(draft.amount) > 0 && (isIncome || draft.category);

  return `
    <div class="stack">
      <p class="muted">
        הוסף כאן הוצאות והכנסות במזומן שלא מופיעות בדפי הבנק או האשראי.
        אפשר גם לדלג.
      </p>

      <div class="card">
        <div class="segmented" role="group" aria-label="סוג רשומה">
          <button data-dir="debit" aria-pressed="${!isIncome}">הוצאה</button>
          <button data-dir="credit" aria-pressed="${isIncome}">הכנסה</button>
        </div>

        <div class="cash-form">
          <label class="range-field">
            <span class="faint">תאריך</span>
            <input type="date" id="cash-date" value="${esc(draft.date)}">
          </label>
          <label class="range-field">
            <span class="faint">סכום</span>
            <input type="number" inputmode="numeric" step="1" min="0" id="cash-amount"
                   class="num" value="${esc(draft.amount)}" placeholder="0">
          </label>
        </div>

        <input type="text" id="cash-desc" class="text-input" placeholder="תיאור (לא חובה)"
               value="${esc(draft.description)}" style="margin-block-start:10px">

        ${
          isIncome
            ? ''
            : `<select class="select ${draft.category ? '' : 'placeholder'}" id="cash-cat"
                       aria-label="קטגוריה" style="margin-block-start:10px">
                 <option value="">— בחר קטגוריה —</option>
                 ${categories
                   .map(
                     (c) =>
                       `<option value="${esc(c)}" ${c === draft.category ? 'selected' : ''}>${esc(c)}</option>`
                   )
                   .join('')}
               </select>`
        }

        <button class="btn btn-primary" id="cash-add" style="margin-block-start:12px"
                ${ready ? '' : 'disabled'} aria-disabled="${ready ? 'false' : 'true'}">
          ${isIncome ? 'הוסף הכנסה' : 'הוסף הוצאה'}
        </button>
      </div>

      ${
        data.items.length
          ? `<div class="card flush">
               ${data.items
                 .map(
                   (e) => `
                 <div class="txn">
                   <div class="txn-main">
                     <div class="txn-desc">${bdi(e.description)}</div>
                     <div class="txn-meta">
                       <span class="num">${esc(dayMonth(e.entry_date))}</span> ·
                       ${e.direction === 'credit' ? 'הכנסה' : esc(e.category || '—')}
                     </div>
                   </div>
                   <div class="txn-amount num" ${
                     e.direction === 'credit' ? 'style="color:var(--income)"' : ''
                   }>${e.direction === 'credit' ? '+' : ''}${money(e.amount)}</div>
                   <div class="txn-actions">
                     <button class="iconbtn" data-del-cash="${esc(e.id)}" aria-label="מחק">✕</button>
                   </div>
                 </div>`
                 )
                 .join('')}
             </div>
             <div class="card pad-sm recon">
               <span>הוצאות במזומן</span><span class="num">${money(data.totals.expense)}</span>
               <span>הכנסות במזומן</span><span class="num">${money(data.totals.income)}</span>
             </div>`
          : '<div class="empty">לא נוספו רשומות מזומן לחודש הזה.</div>'
      }
    </div>`;
}

export function bottom() {
  return `
    <div class="bottombar">
      <button class="btn btn-primary" id="cash-done">המשך לסיכום</button>
    </div>`;
}

export async function refresh() {
  set({ cash: await api.cash() });
}

export function mountBottom(el) {
  el.addEventListener('click', (event) => {
    if (event.target.closest('#cash-done')) navigate('/summary');
  });
}

export function mount(root) {
  const readDraft = () => ({
    ...(get().cashDraft || blankDraft(get())),
    date: root.querySelector('#cash-date')?.value || '',
    amount: root.querySelector('#cash-amount')?.value || '',
    description: root.querySelector('#cash-desc')?.value || '',
    category: root.querySelector('#cash-cat')?.value || '',
  });

  root.addEventListener('input', (event) => {
    if (event.target.closest('#cash-amount, #cash-desc')) {
      // Keep the draft without re-rendering, so typing is not interrupted.
      const draft = readDraft();
      get().cashDraft = draft;
      const btn = root.querySelector('#cash-add');
      if (btn) {
        const ok =
          Number(draft.amount) > 0 && (draft.direction === 'credit' || draft.category);
        btn.disabled = !ok;
        btn.setAttribute('aria-disabled', String(!ok));
      }
    }
  });

  root.addEventListener('change', (event) => {
    if (event.target.closest('#cash-date, #cash-cat, #cash-amount')) {
      set({ cashDraft: readDraft() });
    }
  });

  root.addEventListener('click', async (event) => {
    if (event.target.closest('#cash-done')) return navigate('/summary');

    const dir = event.target.closest('[data-dir]');
    if (dir) {
      set({ cashDraft: { ...readDraft(), direction: dir.dataset.dir } });
      return;
    }

    const del = event.target.closest('[data-del-cash]');
    if (del) {
      try {
        await api.deleteCash(del.dataset.delCash);
        await refresh();
        toast('נמחק');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    if (!event.target.closest('#cash-add')) return;
    const draft = readDraft();
    try {
      await api.addCash({
        date: draft.date,
        description: draft.description,
        amount: Number(draft.amount),
        category: draft.direction === 'credit' ? null : draft.category,
        direction: draft.direction,
      });
      await refresh();
      // Keep the date and direction: entries usually come in runs.
      set({
        cashDraft: { ...blankDraft(get()), date: draft.date, direction: draft.direction },
      });
      toast('נוסף');
    } catch (error) {
      errorToast(error);
    }
  });
}
