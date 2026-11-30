/* One mutation at a time.
 *
 * Every button that changes stored data is a fetch away from its result, and
 * a phone registers a double tap far more readily than a mouse does. Without
 * a guard the second tap ran the whole handler again:
 *
 *   - a cash entry was added twice;
 *   - a second "שמור וזכור להבא" came back 'duplicate', so its undo entry
 *     said no dictionary row had been written while the stored decision said
 *     one had -- undo then left the row behind for ever and the next undo
 *     404'd;
 *   - a second tap on "כן, מחק הכול" took a fresh backup over the first one,
 *     which was the only copy of the data being deleted.
 *
 * A single global lock is the right shape here: this is one person on one
 * screen, and there is no case where two writes should overlap.
 */

let depth = 0;

export function isBusy() {
  return depth > 0;
}

/* Held by api.js around every non-GET request, so the lock covers the exact
 * window in which a second tap would duplicate a write -- without every
 * handler in the app having to remember to take it. */
export function begin() {
  depth += 1;
}

export function end() {
  depth = Math.max(0, depth - 1);
}

/* Run `fn` unless something else is already running. The element, if given,
 * is disabled for the duration so the UI says what the lock is doing. */
export async function run(element, fn) {
  if (depth > 0) return undefined;
  begin();
  const target = element && 'disabled' in element ? element : null;
  if (target) {
    target.disabled = true;
    target.setAttribute('aria-busy', 'true');
  }
  try {
    return await fn();
  } finally {
    end();
    // A re-render may have replaced the button; only re-enable a live one.
    if (target && target.isConnected) {
      target.disabled = false;
      target.removeAttribute('aria-busy');
    }
  }
}
