/* Formatting. Every number produced here is meant to sit inside
 * <span class="num">, which isolates it from the surrounding RTL text. */

/* Expenses render as a POSITIVE magnitude; income gets an explicit +. This
 * sidesteps minus-sign bidi entirely and matches how a budget is read. */
/* Whole shekels only. Agorot are noise in a monthly budget, and rounding at
 * the point of display keeps every screen consistent. The underlying values
 * stay exact -- only what is shown is rounded. */
/* A negative figure keeps its minus: a card refund subtracts from the
 * category it came off, and printing it as a positive would read as another
 * purchase. The sign is U+2212, which sits correctly inside `.num`. */
export function money(value, { sign = '' } = {}) {
  const raw = Math.round(Number(value) || 0);
  const n = Math.abs(raw);
  const minus = raw < 0 ? '−' : '';
  return `${minus}${sign}₪${n.toLocaleString('he-IL', { maximumFractionDigits: 0 })}`;
}

export function moneyExact(value) {
  return money(value);
}

/* A bare integer, for pasting into a spreadsheet. */
export function plainInt(value) {
  return String(Math.round(Math.abs(Number(value) || 0)));
}

export function dayMonth(iso) {
  if (!iso) return '';
  const [y, m, d] = String(iso).split('-');
  return `${d}/${m}`;
}

export function fullDate(iso) {
  if (!iso) return '';
  const [y, m, d] = String(iso).split('-');
  return `${d}/${m}/${y}`;
}

export function pct(share) {
  return `${Math.round((Number(share) || 0) * 100)}%`;
}

export function score(value) {
  return value === null || value === undefined ? '' : `${Math.round(value)}%`;
}

export const SOURCE_HE = { bank: 'עובר ושב', credit: 'כרטיס אשראי', cash: 'מזומן' };

export function sourceChip(source) {
  const label = SOURCE_HE[source] || source;
  const klass = source === 'credit' ? 'chip-credit' : 'chip-bank';
  return `<span class="chip ${klass}">${label}</span>`;
}

/* Three tiers, redundantly encoded. 90+ deliberately returns nothing:
 * the absence of decoration is the signal. */
export function tierFor(matchSource, matchScore) {
  // Sources that carry no score at all: a human, the dictionary, a split the
  // user entered by hand, a cash row they typed. None of them is a guess.
  if (['exact', 'manual', 'dictionary-write', 'split', 'cash', 'learned'].includes(matchSource)) {
    return { klass: '', chip: '' };
  }
  // Number(null) is 0, which IS finite -- so a scoreless row used to render
  // as "⚠ חשוד 0%", the loudest possible label on the one kind of row that
  // was never guessed at.
  if (matchScore === null || matchScore === undefined || matchScore === '') {
    return { klass: '', chip: '' };
  }
  const value = Number(matchScore);
  if (!Number.isFinite(value)) return { klass: '', chip: '' };
  if (value >= 90) return { klass: '', chip: '' };
  if (value >= 70) {
    return {
      klass: 'tier-check',
      chip: `<span class="chip chip-warn num">~${Math.round(value)}%</span>`,
    };
  }
  return {
    klass: 'tier-sus',
    chip: `<span class="chip chip-bad">⚠ חשוד <span class="num">${Math.round(value)}%</span></span>`,
  };
}

export const REASON_HE = {
  below_auto: 'התאמה חלשה',
  below_threshold: 'התאמה חלשה מדי',
  generic_token_only: 'המילה המשותפת כללית מדי',
  ambiguous_match: 'שתי קטגוריות מתאימות באותה מידה',
  no_match: 'אין התאמה במילון',
  income_exact_only: 'הכנסה — מסווגת רק בהתאמה מדויקת',
  settlement: 'חיוב כרטיס אשראי',
};

export const FLAG_HE = {
  possible_internal_transfer: 'ייתכן שזו העברה בין חשבונות שלך',
  settlement_kept_no_itemized: 'אין קובץ פירוט לכרטיס זה — נספר כהוצאה',
  installment: 'תשלומים',
  zero_amount: 'סכום אפס',
};

export const CYCLE_FLAG_HE = {
  in_progress: 'מחזור נוכחי',
  credit_only: 'אשראי בלבד',
  bank_only: 'עובר ושב בלבד',
  no_bank_data: 'אין נתוני עובר ושב',
  partial_bank_coverage: 'נתוני עובר ושב חלקיים',
  partial_credit_coverage: 'נתוני אשראי חלקיים',
  credit_ends_early: 'נתוני אשראי מסתיימים לפני סוף המחזור',
  empty: 'ריק',
};

/* Hebrew singular/plural. "1 תנועות" reads wrong. */
export function plural(n, one, many) {
  return n === 1 ? one : `<span class="num">${n}</span> ${many}`;
}
