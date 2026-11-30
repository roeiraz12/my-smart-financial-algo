/* #/dictionary -- view and edit מילון.xlsx from inside the app.
 *
 * Every change here writes straight into the workbook (backed up first), so
 * the file stays the portable source of truth rather than drifting from what
 * the app believes.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { navigate } from '../router.js';
import { get, set } from '../store.js';
import { errorToast, toast } from '../toast.js';

export function render(state) {
  const data = state.dict;
  if (!data) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  const q = state.dictQuery || '';
  const categories = data.categories.map((c) => c.name);
  const items = q
    ? data.items.filter((i) => i.expense.includes(q) || i.category.includes(q))
    : data.items;

  const grouped = new Map();
  for (const item of items) {
    if (!grouped.has(item.category)) grouped.set(item.category, []);
    grouped.get(item.category).push(item);
  }

  return `
    <div class="stack">
      <div class="spread">
        <span class="muted">
          <span class="num">${data.rows}</span> מפתחות ·
          <span class="num">${data.categories.length}</span> קטגוריות
        </span>
        <button class="btn btn-sm" id="dict-new">+ הוסף</button>
      </div>

      ${
        state.dictAdding
          ? `<div class="card">
               <div class="card-title" style="margin-block-end:8px">מפתח חדש</div>
               <input type="text" class="text-input" id="new-key" placeholder="שם בית העסק כפי שמופיע בדף">
               <select class="select" id="new-cat" style="margin-block-start:8px">
                 <option value="">— בחר קטגוריה —</option>
                 ${categories.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join('')}
               </select>
               <div class="actions-secondary">
                 <button class="btn btn-md btn-primary" id="new-save">שמור</button>
                 <button class="btn btn-md btn-ghost" id="new-cancel">ביטול</button>
               </div>
             </div>`
          : ''
      }

      <input type="search" class="text-input" id="dict-search" placeholder="חיפוש…" value="${esc(q)}">

      ${
        data.conflicts?.length
          ? `<div class="banner banner-bad">
               <strong>${data.conflicts.length} מפתחות מופיעים ביותר מקטגוריה אחת</strong>
               <div class="faint">${data.conflicts
                 .map((c) => `${esc(c.raw[0])} → ${c.categories.map(esc).join(' / ')}`)
                 .join('<br>')}</div>
             </div>`
          : ''
      }

      ${
        grouped.size
          ? [...grouped.entries()]
              .map(
                ([name, rows]) => `
          <details class="group" open>
            <summary class="group-head">
              <span class="name">${esc(name)}</span>
              <span class="faint num">${rows.length}</span>
            </summary>
            <div class="group-body">
              ${rows
                .map(
                  (item) => `
                <div class="txn">
                  <div class="txn-main">
                    <div class="txn-desc">${bdi(item.expense)}</div>
                  </div>
                  <div class="txn-actions">
                    <select class="select-chip" data-dict-cat="${item.excel_row}"
                            aria-label="שנה קטגוריה">
                      ${categories
                        .map(
                          (c) =>
                            `<option value="${esc(c)}" ${c === item.category ? 'selected' : ''}>${esc(c)}</option>`
                        )
                        .join('')}
                    </select>
                    <button class="iconbtn" data-dict-del="${item.excel_row}"
                            aria-label="מחק מפתח">✕</button>
                  </div>
                </div>`
                )
                .join('')}
            </div>
          </details>`
              )
              .join('')
          : '<div class="empty">לא נמצאו מפתחות.</div>'
      }
    </div>`;
}

export function bottom() {
  return `
    <div class="bottombar">
      <button class="btn btn-primary" id="dict-back">חזור</button>
    </div>`;
}

export async function refresh() {
  set({ dict: await api.dictionary() });
}

export function mountBottom(el) {
  el.addEventListener('click', (event) => {
    if (event.target.closest('#dict-back')) history.back();
  });
}

export function mount(root) {
  root.addEventListener('input', (event) => {
    if (event.target.id === 'dict-search') {
      const value = event.target.value;
      // Keep focus: update the query without a re-render on every keystroke.
      get().dictQuery = value;
      clearTimeout(mount._t);
      mount._t = setTimeout(() => set({ dictQuery: value }), 220);
    }
  });

  root.addEventListener('change', async (event) => {
    const sel = event.target.closest('[data-dict-cat]');
    if (!sel) return;
    const row = Number(sel.dataset.dictCat);
    const item = get().dict.items.find((i) => i.excel_row === row);
    try {
      await api.updateDictionary(row, { category: sel.value, expense: item.expense });
      await refresh();
      toast(`${item.expense} → ${sel.value}`);
    } catch (error) {
      errorToast(error);
    }
  });

  root.addEventListener('click', async (event) => {
    if (event.target.closest('#dict-back')) return history.back();
    if (event.target.closest('#dict-new')) return set({ dictAdding: true });
    if (event.target.closest('#new-cancel')) return set({ dictAdding: false });

    if (event.target.closest('#new-save')) {
      const expense = root.querySelector('#new-key').value.trim();
      const category = root.querySelector('#new-cat').value;
      if (!expense || !category) {
        toast('נדרשים גם מפתח וגם קטגוריה', { bad: true });
        return;
      }
      try {
        await api.addDictionary({ expense, category });
        set({ dictAdding: false });
        await refresh();
        toast('נוסף למילון');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const del = event.target.closest('[data-dict-del]');
    if (!del) return;
    const row = Number(del.dataset.dictDel);
    const item = get().dict.items.find((i) => i.excel_row === row);
    if (!confirm(`למחוק את "${item.expense}" מהמילון?`)) return;
    try {
      await api.deleteDictionary(row);
      await refresh();
      toast('נמחק מהמילון');
    } catch (error) {
      errorToast(error);
    }
  });
}
