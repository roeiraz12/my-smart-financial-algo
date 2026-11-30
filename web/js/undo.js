/* The undo stack for the review queue.
 *
 * A mis-tap on a 26-item queue is infuriating, and one of the three actions
 * writes permanently to מילון.xlsx -- so undo MUST also remove that
 * dictionary row. Without it, "remember for next time" is a one-way trap and
 * a single mis-tap poisons every future month.
 *
 * Mirrored to sessionStorage (ids only, no amounts) so an accidental reload
 * mid-queue does not discard twenty decisions.
 */

import { api } from './api.js';
import { session } from './store.js';

const LIMIT = 20;
let stack = [];

export function load() {
  const saved = session.get('undo', []);
  stack = Array.isArray(saved) ? saved.slice(-LIMIT) : [];
  return stack;
}

function persist() {
  session.set('undo', stack);
}

export function push(entry) {
  stack.push(entry);
  if (stack.length > LIMIT) stack.shift();
  persist();
}

export function peek() {
  return stack.length ? stack[stack.length - 1] : null;
}

export function size() {
  return stack.length;
}

export function clear() {
  stack = [];
  persist();
}

/* Returns the popped entry so the caller can navigate back to that card. */
export async function undoLast() {
  const entry = stack.pop();
  persist();
  if (!entry) return null;

  if (entry.action === 'split') {
    for (const id of entry.txnIds) await api.unsplit(id);
    return entry;
  }
  if (entry.action === 'split-group') {
    // A group split leaves some transactions split and others plainly
    // assigned, so both have to be undone and neither may abort the other.
    for (const id of entry.txnIds) {
      await api.unsplit(id).catch(() => {});
      await api.clearDecision(id, false).catch(() => {});
    }
    return entry;
  }
  for (const id of entry.txnIds) {
    // remove_dictionary_row is the load-bearing argument.
    await api.clearDecision(id, Boolean(entry.wroteDictionary));
  }
  return entry;
}

export function describe(entry) {
  if (!entry) return '';
  if (entry.action === 'ignore') return `בטל: התעלמות מ-${entry.description}`;
  if (entry.action === 'split') return `בטל: חלוקת ${entry.description}`;
  if (entry.action === 'split-group') return `בטל: חלוקת הסכום הכולל של ${entry.description}`;
  return `בטל: ${entry.description} → ${entry.category}`;
}
