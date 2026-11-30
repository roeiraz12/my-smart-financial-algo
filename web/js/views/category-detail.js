/* #/summary/:category and #/income -- the audit surface.
 *
 * This is now the ONLY place classifications are checked. There used to be a
 * separate #/auto screen for "what did the matcher decide", which meant
 * reviewing the same transactions twice on two screens with two sets of
 * controls. Everything it did that mattered lives here:
 *
 *   - weak fuzzy matches are HOISTED to the top rather than merely styled.
 *     Styling a row you still have to scan for is not the same as never
 *     having to scan;
 *   - a learned category carries its chip, so nothing the app decided for
 *     itself is applied invisibly;
 *   - and each row can be re-categorized, split, or dropped from the totals.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { dayMonth, money, tierFor } from '../format.js';
import { absorbAgorot, blankParts, partRowsHtml, refreshStatus, statusOf } from '../split.js';
import { get, poke, set } from '../store.js';
import { errorToast, toast } from '../toast.js';

// The same rule the old audit screen used: a fuzzy guess the matcher itself
// had little confidence in. Exact, manual, learned and split rows are never
// suspicious -- a human or the dictionary put them where they are.
function isSuspicious(item) {
  const score = Number(item.match_score);
  return item.match_source === 'fuzzy' && Number.isFinite(score) && score < 70;
}

function learnedChip(item) {
  return item.match_source === 'learned' ? '<span class="chip chip-ok">נלמד</span>' : '';
}

function categorySelect(item, categories) {
  return `
    <select class="select-chip" data-recat="${esc(item.id)}" aria-label="שנה קטגוריה">
      ${categories
        .map(
          (c) => `<option value="${esc(c)}" ${c === item.category ? 'selected' : ''}>${esc(c)}</option>`
        )
        .join('')}
    </select>`;
}

/* Which controls a row gets depends on what the row IS.
 *
 * A split part is a virtual row with a `parent:N` id. Re-pointing its
 * category works (the server updates the stored part), but splitting or
 * ignoring it are silent no-ops: a split keyed on `parent:N` is never read
 * back when the parts are rebuilt, and every rebuilt part is written with
 * ignored=false. So those two are not offered -- undo the split first, then
 * act on the real transaction. */
function actionsFor(item, categories, income) {
  if (income) {
    return `<div class="txn-actions">
              <button class="iconbtn danger" data-drop="${esc(item.id)}"
                      aria-label="הסר מהסיכום">✕</button>
            </div>`;
  }
  if (item.is_split_part) {
    return `<div class="txn-actions">
              ${categorySelect(item, categories)}
              <button class="btn btn-sm" data-unsplit="${esc(item.split_parent_id)}">↩ בטל חלוקה</button>
            </div>`;
  }
  return `<div class="txn-actions">
            ${categorySelect(item, categories)}
            <button class="iconbtn" data-split="${esc(item.id)}" aria-label="חלק הוצאה">✂</button>
            <button class="iconbtn danger" data-drop="${esc(item.id)}"
                    aria-label="הסר מהסיכום">✕</button>
          </div>`;
}

function splitPanel(state, item, categories) {
  const draft = state.detailSplit;
  if (!draft || draft.id !== item.id) return '';
  const status = statusOf(draft.amount, draft.parts);
  return `
    <div class="card split detail-split" id="split-panel">
      <div class="spread">
        <span class="card-title">חלוקת ההוצאה</span>
        <span class="faint num">${money(draft.amount)}</span>
      </div>
      ${partRowsHtml(draft.parts, categories, status)}
      <div class="actions-secondary">
        <button class="btn btn-md btn-primary" id="split-save" ${status.canSave ? '' : 'disabled'}
                aria-disabled="${status.canSave ? 'false' : 'true'}">שמור חלוקה</button>
        <button class="btn btn-md btn-ghost" id="split-cancel">ביטול</button>
      </div>
    </div>`;
}

function txnRow(state, item, categories, income, { showCategory = false } = {}) {
  const tier = tierFor(item.match_source, item.match_score);
  return `
    <div class="txn-wrap">
      <div class="txn ${tier.klass} ${item.ignored ? 'is-ignored' : ''}">
        <div class="txn-main">
          <div class="txn-desc">${bdi(item.description)} ${tier.chip} ${learnedChip(item)}</div>
          <div class="txn-meta"><span class="num">${esc(dayMonth(item.date))}</span> ·
            ${item.source === 'credit' ? 'אשראי' : item.source === 'cash' ? 'מזומן' : 'עו"ש'}
            ${item.card ? ` · ${bdi(item.card)}` : ''}
            ${showCategory && item.category ? ` · ${esc(item.category)}` : ''}
            ${item.matched_key ? ` · מפתח: ${bdi(item.matched_key)}` : ''}
            ${
              item.flags?.includes('possible_internal_transfer')
                ? ' · <span style="color:var(--warn)">ייתכן שזו העברה פנימית</span>'
                : ''
            }
          </div>
        </div>
        <div class="txn-amount num" ${income ? 'style="color:var(--income)"' : ''}>
          ${income ? '+' : ''}${money(item.amount)}
        </div>
        ${actionsFor(item, categories, income)}
      </div>
      ${splitPanel(state, item, categories)}
    </div>`;
}

export function render(state) {
  const data = state.detail;
  if (!data) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  const items = data.items || [];
  if (!items.length) return '<div class="empty">אין תנועות להצגה</div>';

  const total = items.reduce((sum, i) => sum + i.amount, 0);
  const income = data.filter === 'income';
  const categories = state.categories || [];
  const sort = state.detailSort || 'amount_desc';

  const suspicious = income ? [] : items.filter(isSuspicious);
  const rest = income ? items : items.filter((i) => !isSuspicious(i));

  return `
    <div class="stack">
      <div class="spread">
        <div>
          <div class="card-title">${esc(data.title)}</div>
          <div class="faint"><span class="num">${items.length}</span> תנועות ·
            <span class="num">${money(total)}</span></div>
        </div>
        <div class="segmented" style="width:auto">
          <button data-sort="amount_desc" aria-pressed="${sort === 'amount_desc'}">סכום</button>
          <button data-sort="date_desc" aria-pressed="${sort === 'date_desc'}">תאריך</button>
        </div>
      </div>

      ${
        suspicious.length
          ? `<div class="card flush" style="border-color:var(--danger)">
               <div class="group-head">
                 <span class="name">⚠ דורש תשומת לב</span>
                 <span class="chip chip-bad num">${suspicious.length}</span>
               </div>
               <div class="group-body">
                 ${suspicious
                   .map((i) => txnRow(state, i, categories, income, { showCategory: true }))
                   .join('')}
               </div>
             </div>`
          : ''
      }

      <div class="card flush">
        ${rest.map((i) => txnRow(state, i, categories, income)).join('')}
      </div>
    </div>`;
}

export async function refresh(state, { category = null, income = false } = {}) {
  const params = {
    cycle: state.cycle,
    limit: 500,
    sort: state.detailSort || 'amount_desc',
  };
  if (income) {
    params.filter = 'income';
  } else {
    params.filter = 'categorized';
    params.category = category;
  }
  const data = await api.transactions(params);
  data.title = income ? 'הכנסות' : category;
  set({ detail: data, detailSplit: null });
}

/* Re-fetch whichever list is on screen, without the caller having to know
 * which one that is. */
async function reload() {
  const state = get();
  await refresh(state, {
    category: state.detail?.title,
    income: state.detail?.filter === 'income',
  });
}

export function mount(root) {
  root.addEventListener('input', (event) => {
    const field = event.target.closest('.split-amount');
    if (!field) return;
    const draft = get().detailSplit;
    if (!draft) return;
    const parts = [...draft.parts];
    parts[Number(field.dataset.part)] = {
      ...parts[Number(field.dataset.part)],
      amount: field.value,
    };
    // Update the badge and the save button without a full re-render, which
    // would blur the field mid-typing.
    poke({ detailSplit: { ...draft, parts } });
    refreshStatus(root, draft.amount, parts);
  });

  root.addEventListener('change', async (event) => {
    const partCat = event.target.closest('[data-part-cat]');
    if (partCat) {
      const draft = get().detailSplit;
      if (!draft) return;
      const parts = [...draft.parts];
      const i = Number(partCat.dataset.partCat);
      parts[i] = { ...parts[i], category: partCat.value };
      poke({ detailSplit: { ...draft, parts } });
      refreshStatus(root, draft.amount, parts);
      return;
    }

    const select = event.target.closest('select[data-recat]');
    if (!select) return;
    try {
      await api.assign({ txn_id: select.dataset.recat, category: select.value });
      await reload();
      toast(`שונה ל-${select.value}`);
    } catch (error) {
      errorToast(error);
    }
  });

  root.addEventListener('click', async (event) => {
    const state = get();

    // --- split panel ---
    const openSplit = event.target.closest('[data-split]');
    if (openSplit) {
      const item = (state.detail?.items || []).find((i) => i.id === openSplit.dataset.split);
      if (!item) return;
      return set({ detailSplit: { id: item.id, amount: item.amount, parts: blankParts(item.amount) } });
    }
    if (event.target.closest('#split-cancel')) return set({ detailSplit: null });
    if (event.target.closest('#split-add')) {
      const draft = state.detailSplit;
      if (!draft) return;
      return set({ detailSplit: { ...draft, parts: [...draft.parts, { amount: '', category: '' }] } });
    }
    const delPart = event.target.closest('[data-part-del]');
    if (delPart) {
      const draft = state.detailSplit;
      if (!draft) return;
      const parts = [...draft.parts];
      parts.splice(Number(delPart.dataset.partDel), 1);
      return set({ detailSplit: { ...draft, parts } });
    }
    if (event.target.closest('#split-save')) {
      const draft = state.detailSplit;
      if (!draft) return;
      const parts = absorbAgorot(draft.parts, draft.amount);
      if (parts.some((p) => !p.category)) return toast('בחר קטגוריה לכל חלק', { bad: true });
      try {
        await api.split({ txn_id: draft.id, parts });
        await reload();
        toast(`חולק ל-${parts.length} חלקים`);
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const unsplit = event.target.closest('[data-unsplit]');
    if (unsplit) {
      try {
        await api.unsplit(unsplit.dataset.unsplit);
        await reload();
        toast('החלוקה בוטלה');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    // Same effect as התעלם in the queue: the transaction stops counting
    // anywhere, and it can be brought back from הוחרגו on the summary --
    // nothing is deleted from the files.
    const drop = event.target.closest('[data-drop]');
    if (drop) {
      try {
        await api.ignore({ txn_ids: [drop.dataset.drop] });
        await reload();
        toast('הוסר מהסיכום — אפשר להחזיר מ"הוחרגו" בסיכום', { ms: 3500 });
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const sortBtn = event.target.closest('[data-sort]');
    if (!sortBtn) return;
    set({ detailSort: sortBtn.dataset.sort });
    await reload();
  });
}
