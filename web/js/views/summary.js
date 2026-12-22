/* #/summary -- the dashboard, gated until every transaction is decided.
 *
 * The hierarchy the user liked is unchanged: one row per category, tap it to
 * drill into its transactions. What changed is the reading order. The total
 * leads, each category row gives name and amount on one line with the share
 * as a thin rule beneath it, and the reconciliation -- which is an audit
 * tool, not a monthly figure -- is folded away.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { SOURCE_HE, dayMonth, money, moneyExact, pct, plainInt, plural } from '../format.js';
import { navigate } from '../router.js';
import { get, set } from '../store.js';
import { errorToast, toast } from '../toast.js';

function gate(summary) {
  return `
    <div class="stack center" style="padding-block:24px">
      <div style="font-size:38px">📋</div>
      <h2>${plural(summary.review_pending, 'נותרה תנועה אחת לסיווג', 'נותרו')}${summary.review_pending === 1 ? '' : ' תנועות לסיווג'}</h2>
      <p class="muted">
        הסיכום ייפתח אחרי שכל תנועה במחזור תקבל קטגוריה או תסומן כהתעלמות,
        כך שהמספרים תמיד מלאים.
      </p>
      <div class="card">
        <div class="spread"><span class="muted">קבוצות לסיווג</span>
          <span class="num">${summary.review_groups}</span></div>
        <div class="spread" style="margin-block-start:6px"><span class="muted">כבר סווג</span>
          <span class="num">${moneyExact(summary.expense_total - summary.uncategorized.total)}</span></div>
      </div>
      <button class="btn btn-primary" id="to-queue">המשך לתור הסיווג</button>
    </div>`;
}

/* One row per category. The bar is a thin rule under the row rather than the
   row's own background: at fourteen categories a full-bleed fill turned the
   list into stripes and made the names harder to read than the bars. */
function categoryRows(summary) {
  const max = summary.categories[0]?.total || 1;
  return summary.categories
    .map((c) => {
      const width = Math.max((Math.abs(c.total) / Math.abs(max)) * 100, 1.5).toFixed(1);
      return `
      <div class="catrow is-static">
        <div class="cat-top">
          <span class="cat-name">${esc(c.category)}</span>
          <span class="cat-amt num">${money(c.total)}</span>
        </div>
        <div class="cat-bar"><i style="width:${width}%"></i></div>
        <div class="cat-sub">
          <span class="num">${pct(c.share)}</span> ·
          <span class="num">${c.count}</span> עסקאות
        </div>
      </div>`;
    })
    .join('');
}

export function render(state) {
  const summary = state.summary;
  if (!summary) return '<div class="spinner" role="status" aria-label="טוען"></div>';
  if (summary.gated) return gate(summary);

  const recon = summary.reconciliation;
  const txnCount = summary.categories.reduce((n, c) => n + c.count, 0);
  const warnings = (summary.warnings || [])
    .map((w) => `<div class="banner banner-warn">${esc(w.message)}</div>`)
    .join('');

  return `
    <div class="stack">
      <div class="sum-hero">
        <div class="sum-label num">${esc(summary.cycle.label)}</div>
        <div class="sum-total num">${money(summary.expense_total)}</div>
        <div class="sum-sub">
          <span class="num">${txnCount}</span> עסקאות ·
          <span class="num" style="color:var(--income)">+${money(summary.income_total)}</span> הכנסות
        </div>
        <button class="btn btn-sm" id="change-cycle">שנה טווח</button>
      </div>

      ${coverageStrip(summary)}
      ${warnings}
      ${
        summary.finalize?.blocking
          ? `<button class="banner banner-warn" id="to-finalize" style="width:100%;text-align:start">
               נותרו <span class="num">${summary.finalize.blocking}</span> עסקאות בקליטה או זיכויים לסגירה ›
             </button>`
          : ''
      }
      ${
        summary.uncategorized.count
          ? `<div class="banner banner-warn">
               לא מסווג: <span class="num">${money(summary.uncategorized.total)}</span>
               (${plural(summary.uncategorized.count, 'תנועה אחת', 'תנועות')})
             </div>`
          : ''
      }

      <div class="card flush catlist">${categoryRows(summary)}</div>

      <button class="btn btn-md" data-back-to="/expenses" style="width:auto">
        + הוסף הוצאה או ערוך שורה
      </button>

      <button class="btn btn-primary" id="copy-numbers">העתק מספרים לאקסל</button>
      <div class="faint center">
        ${(state.categoryOrder || []).length} שורות + סה"כ, בסדר קבוע — הדבק בעמודה אחת
      </div>

      <details class="card">
        <summary class="spread">
          <span class="card-title">הכנסות ותזרים</span>
          <span class="num" style="color:var(--income)">+${money(summary.income_total)}</span>
        </summary>
        <div class="recon" style="margin-block-start:10px">
          <span>סה"כ נכנס</span><span class="num">${money(summary.income_total)}</span>
          <span>ללא העברות פנימיות משוערות</span>
          <span class="num">${money(summary.income_total_excluding_flagged)}</span>
          <div class="sep"></div>
          <span class="strong">תזרים נטו</span>
          <span class="num strong">${summary.net >= 0 ? '+' : ''}${money(summary.net)}</span>
        </div>
        <button class="btn btn-sm" data-back-to="/income" style="margin-block-start:10px">
          חזרה לרשימת ההכנסות
        </button>
      </details>

      ${deferredSection(state, summary)}
      ${ignoredSection(state, summary)}
      ${auditSection(summary)}
    </div>`;
}

/* Did every row get looked at?
 *
 * The money balancing proves the arithmetic, not the categories. What this
 * says instead is WHO decided -- and it leads with the number that is
 * actionable (how many the app decided, tappable) rather than the reassuring
 * one, because a strip that always says yes is a strip nobody reads.
 *
 * Every number here comes from the audit, and each links to the list that
 * contains exactly that many rows.
 */
function coverageStrip(summary) {
  const audit = summary.audit;
  if (!audit) return '';
  const d = audit.decided || {};
  const items = audit.items || {};
  const clean = audit.balanced && audit.files_clean;

  const verdict = clean
    ? `<span class="chip chip-ok">✓ הכול שובץ</span>`
    : audit.balanced
      ? `<span class="chip chip-miss">⊘ לא אומת מול סכום הקובץ</span>`
      : `<span class="chip chip-bad">✗ פער <span class="num">${money(audit.delta)}</span></span>`;

  return `
    <div class="coverage">
      <div class="coverage-top">
        ${
          d.app
            ? `<button class="coverage-lead" data-back-to="/expenses">
                 <span class="num">${d.app}</span> נקבעו על ידי האפליקציה ›
               </button>`
            : '<span class="coverage-lead is-quiet">הכול סווג על ידך</span>'
        }
        ${verdict}
      </div>
      <div class="coverage-sub">
        נקלטו <span class="num">${audit.window_total.count}</span> שורות ·
        <span class="num">${items.income_count}</span> הכנסה ·
        <span class="num">${items.expense_count}</span> הוצאה
        ${
          audit.splits && audit.splits.parents
            ? ` · <span class="num">${audit.splits.parents}</span> חולקו ל-<span class="num">${audit.splits.parts}</span> חלקים`
            : ''
        }
      </div>
      ${
        d.undecided
          ? `<div class="coverage-open">עוד <span class="num">${d.undecided}</span> שורות בלי החלטה</div>`
          : ''
      }
    </div>`;
}

/* Everything the ✕ in the drill-down took out, and the way back.
 *
 * The drill-down can drop a transaction from the totals; without this list
 * there would be nowhere left in the app to undo that, and a mis-tap would
 * be permanent. */
/* Parts a split pushed to next month. Listed separately from הוחרגו because
 * the undo is different: there is no decision to clear, the whole split has
 * to come apart. */
function deferredSection(state, summary) {
  if (!summary.deferred?.count) return '';
  const items = (state.ignoredList?.items || []).filter((i) => i.match_source === 'deferred');
  return `
    <details class="card">
      <summary class="spread">
        <span class="card-title">נדחו לחודש הבא</span>
        <span class="num">${money(summary.deferred.total)}</span>
      </summary>
      <p class="faint" style="margin-block-start:8px">
        חלקים שסימנת כשייכים לחודש הבא. הם לא נספרים בחודש הזה.
        הם <strong>לא</strong> יופיעו אוטומטית בחודש הבא — תאריך העסקה לא זז.
      </p>
      <div class="card flush" style="margin-block-start:10px">
        ${items
          .map(
            (i) => `
          <div class="txn">
            <div class="txn-main">
              <div class="txn-desc">${bdi(i.description)}</div>
              <div class="txn-meta"><span class="num">${esc(dayMonth(i.date))}</span> ·
                ${esc(SOURCE_HE[i.source] || i.source)}</div>
            </div>
            <div class="txn-amount num">${money(i.amount)}</div>
            <div class="txn-actions">
              <button class="btn btn-sm" data-unsplit="${esc(i.split_parent_id)}">↩ בטל חלוקה</button>
            </div>
          </div>`
          )
          .join('')}
      </div>
    </details>`;
}

function ignoredSection(state, summary) {
  if (!summary.ignored?.count) return '';
  const items = (state.ignoredList?.items || []).filter((i) => i.match_source !== 'deferred');
  return `
    <details class="card">
      <summary class="spread">
        <span class="card-title">הוחרגו</span>
        <span class="num">${plural(summary.ignored.count, 'תנועה אחת', 'תנועות')} ·
          ${money(summary.ignored.total)}</span>
      </summary>
      <p class="faint" style="margin-block-start:8px">
        תנועות שהסרת מהסיכום. הן עדיין בקבצים — החזרה מחזירה אותן לקטגוריה שהייתה להן.
      </p>
      <div class="card flush" style="margin-block-start:10px">
        ${
          items.length
            ? items
                .map(
                  (i) => `
            <div class="txn is-ignored">
              <div class="txn-main">
                <div class="txn-desc">${bdi(i.description)}</div>
                <div class="txn-meta"><span class="num">${esc(dayMonth(i.date))}</span> ·
                  ${esc(SOURCE_HE[i.source] || i.source)}</div>
              </div>
              <div class="txn-amount num">${money(i.amount)}</div>
              <div class="txn-actions">
                <button class="btn btn-sm" data-restore="${esc(i.id)}">החזר</button>
              </div>
            </div>`
                )
                .join('')
            : '<div class="empty">טוען…</div>'
        }
      </div>
    </details>`;
}

const OUTCOME_HE = {
  income: 'הכנסות',
  excluded: 'חיובי אשראי שהוחרגו',
  ignored: 'הוחרגו ידנית',
  deferred: 'נדחה לחודש הבא',
  uncategorized: 'לא מסווג',
  categorized: 'מסווג כהוצאה',
};

/* The audit trail behind the headline: what each file gave us, what it added
 * up to inside the window, and what is left of it. The old version was six
 * numbers with no provenance -- you could see that it balanced but not what
 * it balanced against. */
function rowsLabel(n) {
  return n === 1 ? 'שורה אחת' : `<span class="num">${n}</span> שורות`;
}

function auditSection(summary) {
  const audit = summary.audit;
  if (!audit) return '';
  const recon = summary.reconciliation;

  const files = audit.files
    .filter((f) => f.rows_in)
    .map((f) => {
      const check = f.checksum;
      return `
      <div class="audit-row">
        <span class="audit-name">${esc(SOURCE_HE[f.source] || f.source)}</span>
        <span class="num">${rowsLabel(f.rows_in)}</span>
        <span class="num">${f.dropped ? `הושמטו ${f.dropped}` : 'כולן נקראו'}</span>
      </div>
      ${
        check && check.file_total !== null && check.file_total !== undefined
          ? `<div class="audit-note">
               סכום לפי הקובץ <span class="num">${money(check.file_total)}</span> ·
               חושב <span class="num">${money(check.parsed_total)}</span>
               ${
                 check.ok
                   ? '<span class="chip chip-ok">תואם</span>'
                   : `<span class="chip chip-warn">פער <span class="num">${money(check.gap)}</span></span>`
               }
             </div>`
          : ''
      }`;
    })
    .join('');

  const windowRows = audit.window_rows
    .map(
      (r) => `
      <div class="audit-row">
        <span class="audit-name">${esc(SOURCE_HE[r.source] || r.source)}</span>
        <span class="num">${rowsLabel(r.count)}</span>
        <span class="num">${money(r.total)}</span>
      </div>`
    )
    .join('');

  const outcome = audit.outcome
    .map(
      (o) => `
      <div class="audit-row">
        <span class="audit-name">${esc(OUTCOME_HE[o.key] || o.key)}</span>
        <span class="num">${rowsLabel(o.count)}</span>
        <span class="num">${money(o.total)}</span>
      </div>`
    )
    .join('');

  return `
    <details class="card">
      <summary class="spread">
        <span class="card-title">בדיקת התאמה</span>
        <span class="chip ${audit.balanced ? 'chip-ok' : 'chip-bad'}">
          ${audit.balanced ? 'מאוזן ✓' : `פער <span class="num">${money(audit.delta)}</span>`}
        </span>
      </summary>

      <div class="audit-sec">מה נקרא מהקבצים</div>
      ${files}

      <div class="audit-sec">בטווח שנבחר</div>
      ${windowRows}
      <div class="audit-row audit-total">
        <span class="audit-name">סה"כ שהתקבל</span>
        <span class="num">${rowsLabel(audit.window_total.count)}</span>
        <span class="num">${money(audit.window_total.total)}</span>
      </div>

      <div class="audit-sec">מה נשאר מהם</div>
      ${outcome}
      <div class="audit-row audit-total">
        <span class="audit-name">סה"כ</span>
        <span class="num"></span>
        <span class="num">${money(
          audit.outcome.reduce((sum, o) => sum + o.total, 0)
        )}</span>
      </div>
      <div class="audit-note">
        ההוצאה שבראש המסך היא השורה "מסווג כהוצאה":
        <span class="num">${money(recon.categorized)}</span>.
        חלוקות נספרות פעם אחת בכל צד — ההורה בדרך פנימה, החלקים בדרך החוצה.
      </div>

      <a class="btn btn-sm" style="margin-block-start:12px;width:auto"
         href="/api/export?cycle=${encodeURIComponent(summary.cycle.key)}" download>הורד CSV מלא</a>
    </details>`;
}

export async function refresh(state) {
  const summary = await api.summary(state.cycle);
  // Only fetched when there is something to show: on most months the list is
  // empty and the extra request would buy nothing.
  // One fetch feeds both lists: `ignored` returns deferred split parts too,
  // and the two sections filter it apart.
  const ignoredList =
    summary.ignored?.count || summary.deferred?.count
      ? await api.transactions({ cycle: state.cycle, filter: 'ignored', limit: 500 })
      : null;
  set({ summary, ignoredList });
}

/* A column of bare numbers, in the canonical category order, for pasting
 * straight into one Excel column. Every category emits a row even when unused
 * (0) so the column always has the same length and stays aligned. No ₪, no
 * thousands separators, no percentages -- nothing Excel would refuse to parse
 * as a number. */
function numericColumn(summary, order) {
  const totals = new Map(summary.categories.map((c) => [c.category, c.total]));
  const lines = order.map((name) => plainInt(totals.get(name) || 0));
  const sum = order.reduce((acc, name) => acc + (totals.get(name) || 0), 0);
  lines.push(plainInt(sum));
  return lines.join('\n');
}

async function copyText(text, message) {
  try {
    await navigator.clipboard.writeText(text);
    toast(message);
  } catch {
    toast('ההעתקה נחסמה בדפדפן', { bad: true });
  }
}

export function mount(root) {
  root.addEventListener('click', async (event) => {
    if (event.target.closest('#to-queue')) return navigate('/queue');
    if (event.target.closest('#to-finalize')) return navigate('/finalize');
    if (event.target.closest('#change-cycle')) return navigate('/range');

    if (event.target.closest('#copy-numbers')) {
      const order = get().categoryOrder || [];
      return copyText(
        numericColumn(get().summary, order),
        `${order.length + 1} מספרים הועתקו`
      );
    }

    // Reverting the decision puts the transaction back exactly where it was:
    // if it had an automatic or learned category, that category returns.
    const unsplit = event.target.closest('[data-unsplit]');
    if (unsplit) {
      try {
        await api.unsplit(unsplit.dataset.unsplit);
        await refresh(get());
        toast('החלוקה בוטלה — העסקה חזרה במלואה');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const restore = event.target.closest('[data-restore]');
    if (restore) {
      try {
        await api.clearDecision(restore.dataset.restore, false);
        await refresh(get());
        toast('הוחזר לסיכום');
      } catch (error) {
        errorToast(error);
      }
      return;
    }

    const back = event.target.closest('[data-back-to]');
    if (back) return navigate(back.dataset.backTo);
  });
}
