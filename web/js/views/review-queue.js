/* #/queue -- one card per distinct merchant, three un-mis-tappable actions.
 *
 * The queue is grouped by normalised description: 29 undecided transactions
 * are only 26 distinct merchants, and deciding twice for the same shop is
 * pure waste. The underlying transactions stay distinct -- collapsing them in
 * the DATA would hide a real double charge.
 */

import { api } from '../api.js';
import { run as runOnce } from '../busy.js';
import { bdi, esc } from '../dom.js';
import { absorbAgorot, blankParts, partRowsHtml, refreshStatus, statusOf } from '../split.js';
import { REASON_HE, FLAG_HE, dayMonth, money, sourceChip } from '../format.js';
import { navigate } from '../router.js';
import { get, poke, session, set } from '../store.js';
import { errorToast, toast } from '../toast.js';
import * as undo from '../undo.js';

// Above this a guess is treated as confident; below it the card says so
// plainly. The server never sends a suggestion under 60, so there is no
// separate "hide it" floor to maintain here.
const CONFIDENT = 90;

/* Categories sorted by how often they are used in this cycle: מכולת and
 * נסיעות are the bulk of the taps and belong at the top of the picker. */
function orderedCategories(state) {
  const counts = state.categoryUsage || {};
  return [...(state.categories || [])].sort(
    (a, b) => (counts[b] || 0) - (counts[a] || 0) || a.localeCompare(b, 'he')
  );
}

function guessBlock(group) {
  const best = group.suggestions?.[0];
  if (!best) {
    // Rendering "ZOOMIX → פיצה בכיכר · 0%" is worse than silence: a
    // confident-looking layout around a garbage answer invites a wrong tap.
    const reason = REASON_HE[group.reason] || 'אין ניחוש';
    return `<div class="qguess none">${esc(reason)} · בחר קטגוריה</div>`;
  }
  // The guess is always preselected in the dropdown; the label's job is to say
  // how much to trust it, so a weak one is never disguised as confident.
  const weak = best.score < CONFIDENT;
  return `<div class="qguess ${weak ? 'weak' : ''}">
            ${weak ? '⚠ התאמה חלשה — ' : ''}ניחוש: <strong>${esc(best.category)}</strong> ·
            <span class="num">${Math.round(best.score)}%</span>
            <span class="faint">(${bdi(best.key)})</span>
          </div>`;
}

export function render(state) {
  const queue = state.queue || [];
  if (!queue.length) {
    return `
      <div class="stack center" style="padding-block:30px">
        <div style="font-size:40px">✓</div>
        <h2>התור ריק</h2>
        <p class="muted">כל התנועות במחזור סווגו.</p>
        <button class="btn btn-primary" id="to-finalize">המשך</button>
        <div class="faint">הבא בתור: עסקאות בקליטה וזיכויים, ואז מזומן, ואז הסיכום.</div>
      </div>`;
  }

  const index = Math.min(state.qIndex || 0, queue.length - 1);
  const group = queue[index];
  const best = group.suggestions?.[0];
  // Any guess the server returned is preselected (it already filters below 60).
  // The weak-match label stays visible, so a low-confidence guess is never
  // dressed up as a confident one.
  const preselect = state.qCategory || best?.category || '';
  const categories = orderedCategories(state);

  // Progress counts DECISIONS MADE, not the card index: each decision removes
  // its group from the queue, so an index-based counter sits at 1 forever.
  const done = state.qDone || 0;
  const total = done + queue.length;

  return `
    <div class="stack">
      <div class="row">
        <div class="progress"><i style="width:${((done / Math.max(total, 1)) * 100).toFixed(1)}%"></i></div>
        <span class="faint num">${done + 1} / ${total}</span>
      </div>

      <div class="card qcard">
        <div class="qamount num">${money(group.count > 1 ? group.total : group.amount)}</div>
        ${
          group.count > 1
            ? `<div class="qamount-note">סכום <span class="num">${group.count}</span> עסקאות באותו בית עסק</div>`
            : ''
        }
        <div class="qdesc">${bdi(group.description)}</div>
        <div class="qmeta num">${esc(dayMonth(group.date))}${
          group.cards.length ? ` · ${esc(group.cards.join(' · '))}` : ''
        }</div>
        <div class="row qchips wrap">
          ${group.sources.map((s) => sourceChip(s)).join('')}
          ${
            group.count > 1
              ? `<span class="chip chip-repeat">⟳ <span class="num">${group.count}</span> עסקאות
                   · <span class="num">${money(group.total)}</span></span>`
              : ''
          }
          ${group.flags
            .filter((f) => FLAG_HE[f])
            .map((f) => `<span class="chip chip-warn">${esc(FLAG_HE[f])}</span>`)
            .join('')}
        </div>
        ${guessBlock(group)}
        ${
          group.count > 1
            ? `<details style="margin-block-start:10px;text-align:start">
                 <summary class="faint">הצג פירוט</summary>
                 <div style="margin-block-start:6px">
                   ${group.occurrences
                     .map(
                       (o) =>
                         `<div class="spread faint"><span class="num">${esc(
                           dayMonth(o.date)
                         )}</span><span class="num">${money(o.amount)}</span></div>`
                     )
                     .join('')}
                 </div>
               </details>`
            : ''
        }
      </div>

      <div class="catpick" role="radiogroup" aria-label="בחר קטגוריה">
        ${categories
          .map(
            (c, i) => `
          <button class="catpick-btn ${c === preselect ? 'is-on' : ''}" data-cat="${esc(c)}"
                  role="radio" aria-checked="${c === preselect}">
            ${i < 9 ? `<span class="catpick-key num">${i + 1}</span>` : ''}
            <span class="catpick-name">${esc(c)}</span>
          </button>`
          )
          .join('')}
      </div>

      ${splitPanel(state, group, categories)}

      <div class="actions-primary">
        <button class="btn btn-primary" id="act-once" ${preselect ? '' : 'disabled'}
                aria-disabled="${preselect ? 'false' : 'true'}">סווג רק הפעם</button>
        <div class="actions-secondary">
          <button class="btn btn-md" id="act-remember" ${preselect ? '' : 'disabled'}
                  aria-disabled="${preselect ? 'false' : 'true'}">🔖 שמור וזכור להבא</button>
          <button class="btn btn-md" id="act-split">✂ חלק הוצאה</button>
        </div>
        <button class="btn btn-ghost btn-md" id="act-ignore">התעלם</button>
      </div>

      <div class="kbd-hints faint center">
        <span class="num">1</span>–<span class="num">9</span> קטגוריה ·
        Enter סווג רק הפעם · Shift+Enter שמור וזכור · S חלוקה · Esc התעלם · Ctrl+Z בטל
      </div>
    </div>`;
}

/* Which transaction the split applies to.
 *
 * A split always targets ONE transaction, never the card's group total. When
 * a merchant appears twice in the month the group shows the combined figure,
 * and seeding the panel from that while the server validates against a single
 * transaction is what made every split report "the parts do not equal the
 * total".
 */
export function splitTargetOf(state, group) {
  const chosen = (group.occurrences || []).find((o) => o.id === state.splitTarget);
  return chosen || group.occurrences?.[0] || { id: group.ids[0], amount: group.amount };
}

/* 'group' divides the merchant's combined total for the window; 'single'
 * divides one receipt. Group is the default whenever there is more than one
 * transaction, because "how should this shop's ₪225 be divided" is the
 * question people actually have. */
export function splitMode(state, group) {
  if (group.count <= 1) return 'single';
  return state.splitMode === 'single' ? 'single' : 'group';
}

export function splitBase(state, group) {
  return splitMode(state, group) === 'group'
    ? { amount: group.total, label: `${group.count} עסקאות יחד` }
    : { amount: splitTargetOf(state, group).amount, label: 'עסקה אחת' };
}

/* The split sheet. Parts must sum to the targeted transaction before it can
 * be saved, so a split can never make the month's total drift. */
function splitPanel(state, group, categories) {
  const parts = state.splitParts;
  if (!parts) return '';

  const target = splitTargetOf(state, group);
  const mode = splitMode(state, group);
  const base = splitBase(state, group);
  const { statusHtml, statusClass, canSave } = splitStatus(state, group, parts);

  return `
    <div class="card split" id="split-panel">
      <div class="spread">
        <span class="card-title">חלוקת ההוצאה</span>
        <span class="faint num">${money(base.amount)}</span>
      </div>
      ${
        group.count > 1
          ? `<div style="margin-block-start:8px">
               <div class="segmented" role="group" aria-label="מה לחלק">
                 <button data-split-mode="group" aria-pressed="${mode === 'group'}">
                   הסכום הכולל · ${money(group.total)}
                 </button>
                 <button data-split-mode="single" aria-pressed="${mode === 'single'}">עסקה אחת</button>
               </div>
               ${
                 mode === 'single'
                   ? `<select class="select" id="split-target" style="margin-block-start:8px"
                              aria-label="בחר עסקה לחלוקה">
                        ${group.occurrences
                          .map(
                            (o) =>
                              `<option value="${esc(o.id)}" ${o.id === target.id ? 'selected' : ''}>${esc(
                                dayMonth(o.date)
                              )} · ${money(o.amount)}</option>`
                          )
                          .join('')}
                      </select>`
                   : `<div class="faint" style="margin-block-start:6px">
                        מחלק את כל <span class="num">${group.count}</span> העסקאות יחד.
                      </div>`
               }
             </div>`
          : ''
      }
      ${partRowsHtml(parts, categories, { statusHtml, statusClass })}
      <div class="actions-secondary">
        <button class="btn btn-md btn-primary" id="split-save" ${canSave ? '' : 'disabled'}
                aria-disabled="${canSave ? 'false' : 'true'}">שמור חלוקה</button>
        <button class="btn btn-md btn-ghost" id="split-cancel">ביטול</button>
      </div>
    </div>`;
}

/* The way back to the previous transaction, and the most-used control on
 * this screen after the three actions. A 44px icon with no label was both
 * hard to hit on a phone and hard to recognise as "go back one", so it
 * carries its word and a full-height tap target. */
export function topbarAction(state) {
  const last = undo.peek();
  return `<button class="btn btn-undo" id="act-undo" ${last ? '' : 'disabled'}
            aria-label="${esc(undo.describe(last) || 'חזור לעסקה הקודמת')}">
            <span aria-hidden="true">↶</span> הקודמת
          </button>`;
}

export async function refresh(state) {
  const response = await api.transactions({
    cycle: state.cycle,
    filter: 'review',
    grouped: true,
    limit: 500,
  });
  // Category usage in this cycle, for picker ordering.
  const categorized = await api.transactions({
    cycle: state.cycle,
    filter: 'categorized',
    limit: 500,
  });
  const usage = {};
  for (const item of categorized.items || []) {
    if (item.category) usage[item.category] = (usage[item.category] || 0) + 1;
  }
  const index = Math.min(state.qIndex || 0, Math.max(response.items.length - 1, 0));
  set({
    queue: response.items,
    qIndex: index,
    qCategory: '',
    categoryUsage: usage,
    splitParts: null,
  });
}

function selectedCategory() {
  return get().qCategory || '';
}

/* Highlight one category and enable the actions, without a re-render. */
function pickCategory(root, name) {
  poke({ qCategory: name });
  for (const button of root.querySelectorAll('[data-cat]')) {
    const on = button.dataset.cat === name;
    button.classList.toggle('is-on', on);
    button.setAttribute('aria-checked', String(on));
  }
  for (const id of ['act-remember', 'act-once']) {
    const btn = root.querySelector(`#${id}`);
    if (btn) {
      btn.disabled = !name;
      btn.setAttribute('aria-disabled', String(!name));
    }
  }
}

function bumpDone(delta) {
  const next = Math.max((get().qDone || 0) + delta, 0);
  session.set('qDone', next);
  return next;
}

async function afterDecision(entry, message, actionLabel) {
  undo.push(entry);
  const state = get();
  const done = bumpDone(1);
  await refresh(get());
  set({
    qDone: done,
    qIndex: Math.min(state.qIndex, Math.max(get().queue.length - 1, 0)),
  });
  toast(message, {
    action: actionLabel,
    onAction: () => doUndo(),
  });
}

async function doUndo() {
  try {
    const entry = await undo.undoLast();
    if (!entry) return;
    // Rewind the progress bar too, or it would drift past the real count.
    const done = bumpDone(-1);
    await refresh(get());
    // Navigate back to the card that was just un-decided.
    const index = get().queue.findIndex((g) => g.group_key === entry.groupKey);
    set({ qDone: done, qIndex: index >= 0 ? index : get().qIndex });
    toast('בוטל');
  } catch (error) {
    errorToast(error);
  }
}

/* Only the "which amount" question is the queue's own; everything below it
 * -- the remainder, the save gate, the badge -- is shared with the summary
 * drill-down and lives in split.js. */
function splitStatus(state, group, parts) {
  return statusOf(splitBase(state, group).amount, parts);
}

function updateSplitStatus(root) {
  const state = get();
  const group = state.queue?.[state.qIndex];
  const parts = state.splitParts;
  if (!group || !parts) return;
  refreshStatus(root, splitBase(state, group).amount, parts);
}

function newSplit(state, group) {
  return blankParts(splitBase(state, group).amount);
}

export function mount(root) {
  root.addEventListener('input', (event) => {
    const amount = event.target.closest('.split-amount');
    if (!amount) return;
    const parts = [...(get().splitParts || [])];
    parts[Number(amount.dataset.part)] = {
      ...parts[Number(amount.dataset.part)],
      amount: amount.value,
    };
    // Update the remainder badge and the save button without a full re-render,
    // which would blur the field mid-typing.
    poke({ splitParts: parts });
    updateSplitStatus(root);
  });

  root.addEventListener('change', (event) => {
    if (event.target.id === 'split-target') {
      const next = { ...get(), splitTarget: event.target.value };
      const group = get().queue?.[get().qIndex];
      set({ splitTarget: event.target.value, splitParts: newSplit(next, group) });
      return;
    }

    const partCat = event.target.closest('[data-part-cat]');
    if (partCat) {
      const parts = [...(get().splitParts || [])];
      const i = Number(partCat.dataset.partCat);
      parts[i] = { ...parts[i], category: partCat.value };
      poke({ splitParts: parts });
      updateSplitStatus(root);
    }
  });

  root.addEventListener('click', async (event) => {
    const state = get();
    const group = state.queue?.[state.qIndex];

    const cat = event.target.closest('[data-cat]');
    if (cat) {
      // Repainted in place rather than re-rendered: a full render would close
      // the split sheet and move the buttons under the finger mid-tap.
      pickCategory(root, cat.dataset.cat);
      return;
    }

    if (event.target.closest('#to-finalize')) return navigate('/finalize');
    if (event.target.closest('#to-summary')) return navigate('/summary');

    // --- split panel ---
    if (event.target.closest('#act-split')) {
      if (group) {
        const first = group.occurrences?.[0]?.id || group.ids[0];
        const seed = { ...state, splitTarget: first, splitMode: null };
        set({ splitTarget: first, splitMode: null, splitParts: newSplit(seed, group) });
      }
      return;
    }
    if (event.target.closest('#split-cancel')) {
      return set({ splitParts: null, splitTarget: null, splitMode: null });
    }
    const modeBtn = event.target.closest('[data-split-mode]');
    if (modeBtn) {
      const next = { ...state, splitMode: modeBtn.dataset.splitMode };
      set({ splitMode: modeBtn.dataset.splitMode, splitParts: newSplit(next, group) });
      return;
    }
    if (event.target.closest('#split-add')) {
      return set({ splitParts: [...(state.splitParts || []), { amount: '', category: '' }] });
    }
    const del = event.target.closest('[data-part-del]');
    if (del) {
      const parts = [...(state.splitParts || [])];
      parts.splice(Number(del.dataset.partDel), 1);
      return set({ splitParts: parts });
    }
    if (event.target.closest('#split-save')) {
      if (!group) return;
      return runOnce(event.target.closest('#split-save'), async () => {
        const mode = splitMode(state, group);
        const parts = absorbAgorot(state.splitParts || [], splitBase(state, group).amount);
        if (parts.some((p) => !p.category)) {
          toast('בחר קטגוריה לכל חלק', { bad: true });
          return;
        }
        try {
          const targetIds = mode === 'group' ? group.ids : [splitTargetOf(state, group).id];
          if (mode === 'group') await api.splitGroup({ txn_ids: group.ids, parts });
          else await api.split({ txn_id: targetIds[0], parts });
          set({ splitParts: null, splitTarget: null, splitMode: null });
          await afterDecision(
            {
              groupKey: group.group_key,
              txnIds: targetIds,
              description: group.description,
              action: mode === 'group' ? 'split-group' : 'split',
            },
            mode === 'group'
              ? `הסכום הכולל חולק ל-${parts.length} קטגוריות`
              : `חולק ל-${parts.length} חלקים`,
            'בטל'
          );
        } catch (error) {
          errorToast(error);
        }
      });
    }

    const disabled = event.target.closest('[aria-disabled="true"]');
    if (disabled) {
      // A disabled button that silently does nothing reads as a broken app.
      toast('בחר קטגוריה תחילה');
      return;
    }
    if (!group) return;

    const remember = event.target.closest('#act-remember');
    const once = event.target.closest('#act-once');
    const ignore = event.target.closest('#act-ignore');
    if (!remember && !once && !ignore) return;

    // A double tap used to decide twice; the second "remember" came back
    // 'duplicate' and left undo disagreeing with the stored decision.
    await runOnce(remember || once || ignore, async () => {
    try {
      if (ignore) {
        await api.ignore({ txn_ids: group.ids });
        await afterDecision(
          {
            groupKey: group.group_key,
            txnIds: group.ids,
            description: group.description,
            action: 'ignore',
          },
          `הוחרג: ${group.description}`,
          'בטל'
        );
        return;
      }

      const category = selectedCategory() || state.qCategory;
      if (!category) {
        toast('בחר קטגוריה תחילה');
        return;
      }

      const response = await api.assign({
        txn_ids: group.ids,
        category,
        write_dictionary: Boolean(remember),
        // Only "שמור וזכור להבא" teaches the merchant; a plain classify is a
        // one-off. Explicit, because the server never infers it from
        // write_dictionary (a locked dictionary must not cost the learning).
        remember: Boolean(remember),
      });

      let message = `${group.description} → ${category}`;
      const dict = response.dictionary || {};
      if (dict.status === 'written') {
        message = `נוסף למילון: ${group.description} → ${category}`;
        if (dict.also_applied_to > 0) message += ` · עוד ${dict.also_applied_to} תנועות סווגו`;
        for (const warning of dict.warnings || []) {
          if (warning.code === 'near_duplicate_key') {
            setTimeout(() => toast(warning.message, { ms: 6000 }), 300);
          }
        }
      } else if (dict.status === 'duplicate') {
        message += ' · כבר היה במילון';
      } else if (dict.status === 'failed') {
        // The classification itself is already saved; only the Excel row
        // failed, so say exactly that instead of looking like a total loss.
        message = `${group.description} → ${category} · נשמר`;
        setTimeout(
          () => toast(`${dict.message} — הסיווג נשמר, המילון לא עודכן`, { ms: 6000, bad: true }),
          300
        );
      }

      await afterDecision(
        {
          groupKey: group.group_key,
          txnIds: group.ids,
          description: group.description,
          category,
          action: 'assign',
          wroteDictionary: dict.status === 'written',
        },
        message,
        'בטל'
      );
    } catch (error) {
      if (error.code === 'dictionary_conflict') {
        const detail = error.detail || {};
        const keep = confirm(
          `${error.message}\n\nלחץ אישור כדי לסווג את התנועה בלבד (בלי לשנות את המילון).`
        );
        if (keep) {
          try {
            await api.assign({
              txn_ids: group.ids,
              category: selectedCategory() || state.qCategory,
              write_dictionary: true,
              on_conflict: 'keep_existing',
              // "classify only, without changing the dictionary": a one-off,
              // so no `remember` -- this re-save also un-teaches the attempt
              // the conflicting request had already stored.
            });
            await refresh(get());
            toast('סווג ללא שינוי במילון');
          } catch (inner) {
            errorToast(inner);
          }
        }
        return;
      }
      if (error.code === 'dictionary_locked') {
        // The assignment still committed; only the dictionary write failed.
        await refresh(get());
      }
      errorToast(error);
    }
    });
  });
}

export function mountTopbar(container) {
  container.addEventListener('click', (event) => {
    if (event.target.closest('#act-undo')) doUndo();
  });
}

/* Desktop only. Enter maps to the filled primary so muscle memory and the
 * visual hierarchy agree. */
export function keydown(event, root) {
  if (get().route !== '/queue') return;
  const tag = document.activeElement?.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA') return;

  if (event.key >= '1' && event.key <= '9' && tag !== 'SELECT') {
    const buttons = root.querySelectorAll('[data-cat]');
    const button = buttons[Number(event.key) - 1];
    if (button) {
      pickCategory(root, button.dataset.cat);
      event.preventDefault();
    }
    return;
  }
  if (event.key === 'Enter') {
    event.preventDefault();
    // Enter fires the filled primary, so muscle memory and the visual
    // hierarchy agree.
    root.querySelector(event.shiftKey ? '#act-remember' : '#act-once')?.click();
  } else if (event.key === 's' || event.key === 'S') {
    event.preventDefault();
    root.querySelector('#act-split')?.click();
  } else if (event.key === 'Escape' || event.key === 'x') {
    event.preventDefault();
    root.querySelector('#act-ignore')?.click();
  } else if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'z') {
    event.preventDefault();
    doUndo();
  } else if (event.key === 'j' || event.key === 'k') {
    const state = get();
    const next = state.qIndex + (event.key === 'j' ? 1 : -1);
    if (next >= 0 && next < state.queue.length) set({ qIndex: next });
  }
}
