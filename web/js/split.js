/* The split sheet, minus any idea of where it is being shown.
 *
 * The review queue splits a MERCHANT -- possibly several transactions at
 * once -- while the summary drill-down splits one transaction it is already
 * looking at. Everything below the question "which amount am I dividing" is
 * identical in both, so it lives here once: seeding the rows, the running
 * remainder, whether the thing can be saved, and the agorot the user never
 * typed.
 */

import { esc } from './dom.js';
import { money } from './format.js';
import { get } from './store.js';

/* "This part is next month's." Not a category -- a marker that the part
 * should not count in this window at all. The server is the source of the
 * string; the client only has to know where to offer it. */
export function deferredCategory() {
  return get().deferredCategory || 'חודש הבא';
}

/* Two rows, the first holding the whole amount. Starting from the full
 * figure means the first thing the user types is the part they actually
 * care about, and the remainder falls out. */
export function blankParts(amount) {
  return [
    { amount: String(Math.round(Number(amount) || 0)), category: '' },
    { amount: '', category: '' },
  ];
}

/* The single source of truth for whether a split can be saved, and for what
 * the badge says. Reporting "balanced" while the save button stays disabled
 * -- because a category is missing -- just leaves the user stuck, so the two
 * blocking conditions are reported separately.
 *
 * Compared in whole shekels, because that is what the user types. The agorot
 * are reconciled at save time rather than being made the user's problem. */
export function statusOf(amount, parts) {
  const original = Math.round(Number(amount) || 0);
  const entered = parts.reduce((sum, p) => sum + (Number(p.amount) || 0), 0);
  const remainder = Math.round((original - entered) * 100) / 100;
  const amountsOk = Math.abs(remainder) < 0.005 && parts.every((p) => Number(p.amount) > 0);
  const categoriesOk = parts.every((p) => !Number(p.amount) || p.category);

  if (!amountsOk) {
    return {
      statusHtml: `נותר <span class="num">${money(remainder)}</span>`,
      statusClass: 'chip-warn',
      canSave: false,
    };
  }
  if (!categoriesOk) {
    return { statusHtml: 'בחר קטגוריה לכל חלק', statusClass: 'chip-warn', canSave: false };
  }
  return { statusHtml: 'מאוזן', statusClass: 'chip-ok', canSave: true };
}

/* The amount/category rows, the add button and the status chip. The caller
 * owns the surrounding card and the save/cancel buttons, because those differ
 * between the two screens. */
export function partRowsHtml(parts, categories, status) {
  const defer = deferredCategory();
  return `
    ${parts
      .map(
        (p, i) => `
      <div class="split-row">
        <input class="split-amount num" type="number" inputmode="numeric" step="1" min="0"
               data-part="${i}" value="${p.amount === '' ? '' : esc(p.amount)}"
               aria-label="סכום חלק ${i + 1}">
        <select class="select-chip ${p.category === defer ? 'is-deferred' : ''}"
                data-part-cat="${i}" aria-label="קטגוריה לחלק ${i + 1}">
          <option value="">— קטגוריה —</option>
          <option value="${esc(defer)}" ${p.category === defer ? 'selected' : ''}>↷ ${esc(defer)}</option>
          ${categories
            .map(
              (c) => `<option value="${esc(c)}" ${c === p.category ? 'selected' : ''}>${esc(c)}</option>`
            )
            .join('')}
        </select>
        ${
          parts.length > 2
            ? `<button class="iconbtn" data-part-del="${i}" aria-label="הסר חלק">✕</button>`
            : '<span style="width:44px"></span>'
        }
      </div>`
      )
      .join('')}
    <div class="spread" style="margin-block-start:8px">
      <button class="btn btn-sm" id="split-add">+ הוסף חלק</button>
      <span class="chip ${status.statusClass}" id="split-status">${status.statusHtml}</span>
    </div>
    <div class="faint" id="split-hint" style="margin-block-start:8px">${deferHint(parts)}</div>`;
}

function deferHint(parts) {
  const defer = deferredCategory();
  const pushed = parts.filter((p) => p.category === defer);
  if (!pushed.length) {
    return `חלק ששייך לחודש הבא — בחר לו <strong>↷ ${esc(defer)}</strong> והוא לא ייספר כאן.`;
  }
  const sum = pushed.reduce((n, p) => n + (Number(p.amount) || 0), 0);
  return `<strong>${money(sum)}</strong> מסומנים כחודש הבא ולא ייספרו בחודש הזה.`;
}

/* Update the badge, the save button, the deferred chips and the hint in
 * place, so typing an amount does not trigger a re-render that would blur the
 * field mid-digit. */
export function refreshStatus(root, amount, parts) {
  const status = statusOf(amount, parts);
  const badge = root.querySelector('#split-status');
  if (badge) {
    badge.className = `chip ${status.statusClass}`;
    badge.innerHTML = status.statusHtml;
  }
  const save = root.querySelector('#split-save');
  if (save) {
    save.disabled = !status.canSave;
    save.setAttribute('aria-disabled', String(!status.canSave));
  }
  const defer = deferredCategory();
  root.querySelectorAll('[data-part-cat]').forEach((select) => {
    const part = parts[Number(select.dataset.partCat)];
    select.classList.toggle('is-deferred', part?.category === defer);
  });
  const hint = root.querySelector('#split-hint');
  if (hint) hint.innerHTML = deferHint(parts);
  return status;
}

/* The user typed whole shekels against an amount that may carry agorot. Put
 * the remainder on the last part so the split still sums exactly and no money
 * is invented or lost. Returns the parts to send to the server. */
export function absorbAgorot(parts, exact) {
  const out = parts
    .map((p) => ({ amount: Number(p.amount), category: p.category }))
    .filter((p) => p.amount > 0);
  if (!out.length) return out;
  const typed = out.reduce((sum, p) => sum + p.amount, 0);
  out[out.length - 1].amount =
    Math.round((out[out.length - 1].amount + (exact - typed)) * 100) / 100;
  return out;
}
