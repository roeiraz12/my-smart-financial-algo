/* Toasts live outside the view root, so they survive a full re-render. */

const el = document.getElementById('toast');
const msgEl = el.querySelector('.msg');
const actionEl = document.getElementById('toast-action');
let timer = null;

export function toast(message, { action = null, onAction = null, ms = 2000, bad = false } = {}) {
  clearTimeout(timer);
  msgEl.textContent = message;
  el.classList.toggle('bad', Boolean(bad));
  el.hidden = false;

  if (action && onAction) {
    actionEl.textContent = action;
    actionEl.hidden = false;
    actionEl.onclick = () => {
      hide();
      onAction();
    };
  } else {
    actionEl.hidden = true;
    actionEl.onclick = null;
  }

  requestAnimationFrame(() => el.classList.add('show'));
  // Short on purpose: the undo button in the top bar is always available, so
  // the toast was never the only path back from a mis-tap.
  if (ms > 0) timer = setTimeout(hide, ms);
}

export function hide() {
  clearTimeout(timer);
  el.classList.remove('show');
  timer = setTimeout(() => {
    el.hidden = true;
  }, 200);
}

/* A server-side failure gets a persistent toast, not a disappearing one:
 * silent divergence between the UI and the server is worse than a visible
 * error that stays put. */
export function errorToast(error) {
  const hint = error?.hint ? ` · ${error.hint}` : '';
  toast(`${error?.message || 'שגיאה'}${hint}`, { ms: 0, bad: true, action: 'סגור', onAction: hide });
}
