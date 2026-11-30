/* #/server-down.
 *
 * The failure you will actually hit on the phone is not "no Wi-Fi" -- it is
 * the laptop going to sleep, and navigator.onLine reports true in exactly
 * that case. So this is a real screen with the restart command, not a
 * spinner that never resolves.
 */

import { api } from '../api.js';
import { navigate } from '../router.js';
import { set } from '../store.js';

export function render(state) {
  return `
    <div class="stack center" style="padding-block:30px">
      <div style="font-size:38px">🔌</div>
      <h2>השרת לא פועל</h2>
      <p class="muted">
        האפליקציה קוראת את הקבצים מהמחשב, ולכן היא זקוקה לשרת שירוץ שם.
        ייתכן שהמחשב נכנס למצב שינה.
      </p>
      <div class="card" style="text-align:start">
        <div class="faint" style="margin-block-end:6px">הרץ במחשב:</div>
        <code>.\\.venv\\Scripts\\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000</code>
      </div>
      <button class="btn btn-primary" id="retry">נסה שוב</button>
      ${
        !state.secureContext
          ? `<div class="banner banner-info" style="text-align:start">
               הקשר מאובטח: לא · התקנה כאפליקציה אינה זמינה ב-HTTP.
               האפליקציה עצמה עובדת במלואה בדפדפן.
             </div>`
          : ''
      }
    </div>`;
}

export function mount(root) {
  root.addEventListener('click', async (event) => {
    if (!event.target.closest('#retry')) return;
    try {
      await api.health();
      set({ serverDown: false });
      navigate('/load');
    } catch {
      set({ serverDown: true });
    }
  });
}
