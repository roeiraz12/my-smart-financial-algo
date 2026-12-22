/* #/income and #/expenses -- the two halves of the month, in order.
 *
 * These used to hang off the summary as drill-downs, which made the end of
 * the flow branch: you went in, came back, went in somewhere else. Now they
 * are steps. Income first, then expenses, then the summary of both, in a
 * straight line.
 *
 * The expenses screen is also the audit surface: every classified row is on
 * it, grouped by category, with the weakest automatic guesses hoisted to the
 * top and a filter for who decided each row -- the app or you. That is the
 * axis that matters: the money balancing says the arithmetic is right, not
 * that the categories are.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { dayMonth, money, tierFor } from '../format.js';
import { absorbAgorot, blankParts, partRowsHtml, refreshStatus, statusOf } from '../split.js';
import { navigate } from '../router.js';
import { get, poke, set } from '../store.js';
import { errorToast, toast } from '../toast.js';

const isIncome = (state) => state.route === '/income';

// The same rule the deleted audit screen used: a fuzzy guess the matcher
// itself had little confidence in. Exact, manual, learned and split rows are
// never suspicious -- a human or the dictionary put them where they are.
function isSuspicious(item) {
  const score = Number(item.match_score);
  return item.match_source === 'fuzzy' && Number.isFinite(score) && score < 70;
}

function learnedChip(item) {
  return item.match_source === 'learned' ? '<span class="chip chip-ok">נלמד</span>' : '';
}

function categorySelect(item, categories) {
  return `
    <select class="select-chip" data-recat="${esc(item.id)}" aria-label="העבר לקטגוריה אחרת">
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
 * category works, but splitting or ignoring it are silent no-ops: a split
 * keyed on that id is never read back, and every rebuilt part is written with
 * ignored=false. Undo the split first, then act on the real transaction. */
function actionsFor(item, categories, income) {
  if (income) {
    return `<div class="txn-actions">
              <button class="iconbtn" data-amount="${esc(item.id)}"
                      aria-label="שנה סכום" title="שנה סכום">✎</button>
              <button class="iconbtn danger" data-drop="${esc(item.id)}"
                      aria-label="הסר מהסיכום" title="הסר מהסיכום">✕</button>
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
            <button class="iconbtn" data-amount="${esc(item.id)}"
                    aria-label="שנה סכום" title="שנה סכום">✎</button>
            <button class="iconbtn" data-split="${esc(item.id)}"
                    aria-label="חלק הוצאה" title="חלק הוצאה">✂</button>
            <button class="iconbtn danger" data-drop="${esc(item.id)}"
                    aria-label="הסר מהסיכום" title="הסר מהסיכום">✕</button>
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

/* Change what a transaction is worth to this month.
 *
 * A shared grocery run that someone paid part of back is not cash income --
 * recording it that way inflates both sides of the month. The honest record
 * is that the expense was smaller, so the amount itself is edited and the
 * original is kept only for the audit log. */
function amountPanel(state, item) {
  const draft = state.amountEdit;
  if (!draft || draft.id !== item.id) return '';
  const value = draft.value;
  const ok = Number(value) > 0;
  return `
    <div class="card split detail-split" id="amount-panel">
      <div class="spread">
        <span class="card-title">שינוי סכום</span>
        <span class="faint num">${money(item.amount)} בקובץ</span>
      </div>
      <div class="row" style="margin-block-start:8px;gap:8px">
        <input class="split-amount num" type="number" inputmode="decimal" step="1" min="0"
               id="amount-input" value="${esc(value)}" aria-label="הסכום שנשאר עליכם">
        <button class="btn btn-md btn-primary" id="amount-save" ${ok ? '' : 'disabled'}>שמור</button>
      </div>
      <div class="faint" style="margin-block-start:6px">
        הזן את מה שנשאר עליכם אחרי ההחזר. ההפרש פשוט לא נספר — לא נרשם כהכנסה.
      </div>
      <div class="actions-secondary">
        ${
          item.amount_overridden
            ? '<button class="btn btn-md" id="amount-reset">החזר לסכום מהקובץ</button>'
            : ''
        }
        <button class="btn btn-md btn-ghost" id="amount-cancel">ביטול</button>
      </div>
    </div>`;
}

function txnRow(state, item, categories, income, { showCategory = false, repeats = 0 } = {}) {
  const tier = tierFor(item.match_source, item.match_score);
  return `
    <div class="txn-wrap">
      <div class="txn ${tier.klass}">
        <div class="txn-main">
          <div class="txn-desc">${bdi(item.description)} ${tier.chip} ${learnedChip(item)}
            ${repeats > 1 ? `<span class="txn-repeat">⟳ ${repeats} עסקאות</span>` : ''}
            ${item.amount_overridden ? '<span class="txn-repeat">סכום שונה</span>' : ''}
          </div>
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
      ${amountPanel(state, item)}
    </div>`;
}

/* Who decided. Counts come from the summary's audit, so the number on the
 * chip and the length of the list it filters to are the same number. */
function filterChips(state) {
  const decided = state.summary?.audit?.decided;
  if (!decided) return '';
  const active = state.ledgerFilter || 'all';
  const chip = (key, label, count) => `
    <button class="ledger-chip ${active === key ? 'is-on' : ''}" data-ledger-filter="${key}"
            aria-pressed="${active === key}">
      ${esc(label)} <span class="num">${count}</span>
    </button>`;
  return `
    <div class="ledger-chips">
      ${chip('all', 'הכל', decided.total)}
      ${chip('app', 'האפליקציה החליטה', decided.app)}
      ${chip('human', 'אתה החלטת', decided.human)}
    </div>`;
}

/* How many times each merchant charged this month. A row that is one of
 * several is easy to mistake for the whole of that shop's spending. */
function repeatCounts(items) {
  const counts = new Map();
  for (const i of items) counts.set(i.description, (counts.get(i.description) || 0) + 1);
  return counts;
}

export function render(state) {
  const data = state.ledger;
  const income = isIncome(state);
  if (!data) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  const items = data.items || [];
  const categories = state.categories || [];
  const total = items.reduce((sum, i) => sum + i.amount, 0);

  if (income) {
    return `
      <div class="stack">
        <div class="ledger-head">
          <div class="ledger-title">הכנסות החודש</div>
          <div class="ledger-sum num" style="color:var(--income)">+${money(total)}</div>
        </div>
        <p class="faint">
          <span class="num">${items.length}</span> תנועות. הכנסה לא מקבלת קטגוריה —
          עבור עליהן ותסיר מה שלא שייך לחודש הזה.
        </p>
        ${
          items.length
            ? `<div class="card flush">${items
                .map((i) => txnRow(state, i, categories, true))
                .join('')}</div>`
            : '<div class="empty">אין הכנסות בטווח הזה.</div>'
        }
      </div>`;
  }

  // Already filtered: the chip refetches with the server's own `app`/`human`
  // filter, which is scoped identically to the count on the chip. Filtering
  // again here would be a second rule to keep in step with that one.
  const filtered = items;

  const suspicious = filtered.filter(isSuspicious);
  const rest = filtered.filter((i) => !isSuspicious(i));
  const collapsed = state.ledgerCollapsed || {};

  const repeats = repeatCounts(items);
  const groups = new Map();
  for (const item of rest) {
    const key = item.category || 'ללא קטגוריה';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item);
  }
  const ordered = [...groups.entries()]
    .map(([name, rows]) => ({ name, rows, total: rows.reduce((s, r) => s + r.amount, 0) }))
    .sort((a, b) => b.total - a.total);

  return `
    <div class="stack">
      <div class="ledger-head">
        <div class="ledger-title">הוצאות החודש</div>
        <div class="ledger-sum num">${money(total)}</div>
      </div>
      ${filterChips(state)}
      ${manualExpense(state)}
      <p class="faint">
        <span class="num">${filtered.length}</span> שורות ב-<span class="num">${ordered.length}</span>
        קטגוריות. בכל שורה אפשר להעביר קטגוריה, לחלק או להסיר.
      </p>

      ${
        suspicious.length
          ? `<div class="card flush" style="border-color:var(--danger)">
               <div class="group-head">
                 <span class="name">⚠ דורש תשומת לב</span>
                 <span class="chip chip-bad num">${suspicious.length}</span>
               </div>
               <div class="group-body">
                 ${suspicious
                   .map((i) =>
                     txnRow(state, i, categories, false, {
                       showCategory: true,
                       repeats: repeats.get(i.description) || 1,
                     })
                   )
                   .join('')}
               </div>
             </div>`
          : ''
      }

      ${
        ordered.length
          ? ordered
              .map(
                (g) => `
        <div class="card flush catgroup">
          <button class="group-head" data-cat-toggle="${esc(g.name)}"
                  aria-expanded="${!collapsed[g.name]}">
            <span class="group-chev" aria-hidden="true">${collapsed[g.name] ? '‹' : '⌄'}</span>
            <span class="name">${esc(g.name)}</span>
            <span class="faint num">${g.rows.length}</span>
            <span class="total num">${money(g.total)}</span>
          </button>
          ${
            collapsed[g.name]
              ? ''
              : `<div class="group-body">${g.rows
                  .map((i) =>
                    txnRow(state, i, categories, false, {
                      repeats: repeats.get(i.description) || 1,
                    })
                  )
                  .join('')}</div>`
          }
        </div>`
              )
              .join('')
          : '<div class="empty">אין שורות שתואמות את הסינון.</div>'
      }
    </div>`;
}

/* An expense that reached no statement -- cash, or something a shop never
 * charged the card for. Stored exactly like a cash entry, because that is
 * what it is; it lands in the list below with its category already set. */
function manualExpense(state) {
  const draft = state.manualDraft;
  if (!draft) {
    return `
      <button class="btn btn-md" id="manual-open" style="width:auto">+ הוסף הוצאה ידנית</button>`;
  }
  const categories = state.categories || [];
  const ready = Number(draft.amount) > 0 && draft.category;
  return `
    <div class="card">
      <div class="card-title">הוצאה ידנית</div>
      <p class="faint" style="margin-block-start:4px">הוצאה שלא מופיעה באף דף.</p>
      <div class="cash-form">
        <label class="range-field">
          <span class="faint">תאריך</span>
          <input type="date" id="manual-date" value="${esc(draft.date)}">
        </label>
        <label class="range-field">
          <span class="faint">סכום</span>
          <input type="number" inputmode="decimal" step="1" min="0" id="manual-amount"
                 class="num" value="${esc(draft.amount)}" placeholder="0">
        </label>
      </div>
      <input type="text" id="manual-desc" class="text-input" placeholder="תיאור"
             value="${esc(draft.description)}" style="margin-block-start:10px">
      <select class="select ${draft.category ? '' : 'placeholder'}" id="manual-cat"
              aria-label="קטגוריה" style="margin-block-start:10px">
        <option value="">— בחר קטגוריה —</option>
        ${categories
          .map(
            (c) => `<option value="${esc(c)}" ${c === draft.category ? 'selected' : ''}>${esc(c)}</option>`
          )
          .join('')}
      </select>
      <div class="actions-secondary">
        <button class="btn btn-md btn-primary" id="manual-save" ${ready ? '' : 'disabled'}>הוסף</button>
        <button class="btn btn-md btn-ghost" id="manual-cancel">ביטול</button>
      </div>
    </div>`;
}

export function bottom(state) {
  const next = isIncome(state) ? '/expenses' : '/summary';
  const label = isIncome(state) ? 'המשך להוצאות' : 'המשך לסיכום';
  return `
    <div class="bottombar">
      <button class="btn btn-primary" data-ledger-next="${next}">${label}</button>
    </div>`;
}

export async function refresh(state) {
  const income = state.route === '/income';
  const filter = income ? 'income' : state.ledgerFilter && state.ledgerFilter !== 'all'
    ? state.ledgerFilter
    : 'categorized';
  const [ledger, summary] = await Promise.all([
    api.transactions({ cycle: state.cycle, filter, limit: 500, sort: 'amount_desc' }),
    income ? Promise.resolve(state.summary) : api.summary(state.cycle),
  ]);
  set({ ledger, detailSplit: null, amountEdit: null, ...(summary ? { summary } : {}) });
}

async function reload() {
  await refresh(get());
}

function readManual(root) {
  const draft = get().manualDraft || {};
  return {
    ...draft,
    date: root.querySelector('#manual-date')?.value || draft.date || '',
    amount: root.querySelector('#manual-amount')?.value ?? draft.amount ?? '',
    description: root.querySelector('#manual-desc')?.value ?? draft.description ?? '',
    category: root.querySelector('#manual-cat')?.value ?? draft.category ?? '',
  };
}

export function mountBottom(el) {
  el.addEventListener('click', (event) => {
    const next = event.target.closest('[data-ledger-next]');
    if (next) navigate(next.dataset.ledgerNext);
  });
}

export function mount(root) {
  root.addEventListener('input', (event) => {
    if (event.target.id === 'amount-input') {
      const draft = get().amountEdit;
      if (!draft) return;
      poke({ amountEdit: { ...draft, value: event.target.value } });
      const save = root.querySelector('#amount-save');
      if (save) save.disabled = !(Number(event.target.value) > 0);
      return;
    }
    if (event.target.closest('#manual-amount, #manual-desc')) {
      poke({ manualDraft: readManual(root) });
      const save = root.querySelector('#manual-save');
      const d = get().manualDraft;
      if (save) save.disabled = !(Number(d.amount) > 0 && d.category);
      return;
    }

    const field = event.target.closest('.split-amount');
    if (!field) return;
    const draft = get().detailSplit;
    if (!draft) return;
    const parts = [...draft.parts];
    parts[Number(field.dataset.part)] = {
      ...parts[Number(field.dataset.part)],
      amount: field.value,
    };
    // Update the badge without a re-render, which would blur the field.
    poke({ detailSplit: { ...draft, parts } });
    refreshStatus(root, draft.amount, parts);
  });

  root.addEventListener('change', async (event) => {
    if (event.target.closest('#manual-date, #manual-cat, #manual-amount')) {
      return set({ manualDraft: readManual(root) });
    }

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
      toast(`הועבר ל-${select.value}`);
    } catch (error) {
      errorToast(error);
    }
  });

  root.addEventListener('click', async (event) => {
    const state = get();

    // --- what a transaction is worth to this month ---
    const openAmount = event.target.closest('[data-amount]');
    if (openAmount) {
      const item = (state.ledger?.items || []).find((i) => i.id === openAmount.dataset.amount);
      if (!item) return;
      return set({
        detailSplit: null,
        amountEdit: { id: item.id, value: String(Math.round(item.amount)) },
      });
    }
    if (event.target.closest('#amount-cancel')) return set({ amountEdit: null });
    if (event.target.closest('#amount-save')) {
      const draft = state.amountEdit;
      if (!draft) return;
      try {
        await api.setAmount(draft.id, Number(draft.value));
        set({ amountEdit: null });
        await reload();
        toast('הסכום עודכן');
      } catch (error) {
        errorToast(error);
      }
      return;
    }
    if (event.target.closest('#amount-reset')) {
      const draft = state.amountEdit;
      if (!draft) return;
      try {
        await api.setAmount(draft.id, null);
        set({ amountEdit: null });
        await reload();
        toast('הוחזר הסכום מהקובץ');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    // --- an expense that reached no statement ---
    if (event.target.closest('#manual-open')) {
      return set({
        manualDraft: {
          date: state.range?.end || new Date().toISOString().slice(0, 10),
          amount: '',
          description: '',
          category: '',
        },
      });
    }
    if (event.target.closest('#manual-cancel')) return set({ manualDraft: null });
    if (event.target.closest('#manual-save')) {
      const draft = readManual(root);
      if (!(Number(draft.amount) > 0 && draft.category)) return;
      try {
        await api.addCash({
          date: draft.date,
          description: draft.description || 'הוצאה ידנית',
          amount: Number(draft.amount),
          category: draft.category,
          direction: 'debit',
        });
        set({ manualDraft: null });
        await reload();
        toast('ההוצאה נוספה');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const chip = event.target.closest('[data-ledger-filter]');
    if (chip) {
      set({ ledgerFilter: chip.dataset.ledgerFilter });
      return reload();
    }

    const toggle = event.target.closest('[data-cat-toggle]');
    if (toggle) {
      const name = toggle.dataset.catToggle;
      const collapsed = { ...(state.ledgerCollapsed || {}) };
      collapsed[name] = !collapsed[name];
      return set({ ledgerCollapsed: collapsed });
    }

    // --- split sheet ---
    const openSplit = event.target.closest('[data-split]');
    if (openSplit) {
      const item = (state.ledger?.items || []).find((i) => i.id === openSplit.dataset.split);
      if (!item) return;
      return set({
        detailSplit: { id: item.id, amount: item.amount, parts: blankParts(item.amount) },
      });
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

    // Same effect as התעלם in the queue: the row stops counting anywhere, and
    // it can be brought back from הוחרגו on the summary. Nothing is deleted
    // from the files.
    const drop = event.target.closest('[data-drop]');
    if (drop) {
      try {
        await api.ignore({ txn_ids: [drop.dataset.drop] });
        await reload();
        toast('הוסר — אפשר להחזיר מ"הוחרגו" בסיכום', { ms: 3500 });
      } catch (error) {
        errorToast(error);
      }
    }
  });
}
