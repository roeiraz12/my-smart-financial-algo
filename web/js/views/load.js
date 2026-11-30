/* #/load -- the landing page.
 *
 * One square per file that still needs supplying. Tapping a square lists the
 * matching files sitting in the Downloads folder: a web page cannot aim a
 * file dialog at a folder, but the server runs on this machine, so it can
 * simply show what is there. A normal file picker stays available as a
 * fallback for anything stored elsewhere.
 *
 * The dictionary square only appears when there is no dictionary yet. It
 * accumulates over months and is edited in the app, so re-uploading it is
 * exactly what you do NOT want to do.
 */

import { api } from '../api.js';
import { bdi, esc } from '../dom.js';
import { fullDate } from '../format.js';
import { navigate } from '../router.js';
import { get, set } from '../store.js';
import { errorToast, toast } from '../toast.js';

const SQUARES = [
  {
    kind: 'bank',
    title: 'דף בנק',
    sub: 'עובר ושב',
    hint: 'קובץ התנועות שהורדת מאתר הבנק',
    icon: '🏦',
  },
  {
    kind: 'credit',
    title: 'דף חברת אשראי',
    sub: 'פירוט עסקאות',
    hint: 'פירוט העסקאות שהורדת מחברת האשראי',
    icon: '💳',
  },
  {
    kind: 'dictionary',
    title: 'מילון קטגוריות',
    sub: 'מילון',
    hint: 'נדרש פעם אחת בלבד — אחר כך הוא מתעדכן מעצמו',
    icon: '📖',
  },
];

function fileSummary(kind, entry) {
  const info = entry?.info;
  if (!info) return '';
  if (kind === 'dictionary') {
    return `<span class="num">${info.rows}</span> מפתחות · <span class="num">${info.categories ?? ''}</span> קטגוריות`;
  }
  const range = info.date_range
    ? `${fullDate(info.date_range[0])}–${fullDate(info.date_range[1])}`
    : '';
  const noun = kind === 'credit' ? 'עסקאות' : 'תנועות';
  return `<span class="num">${info.rows_out}</span> ${noun} · <span class="num">${range}</span>`;
}

function square(spec, entry, state) {
  const have = Boolean(entry?.resolved) && !entry?.sniffError;
  const broken = Boolean(entry?.sniffError);
  const open = state.pickerFor === spec.kind;

  return `
    <div class="tile ${have ? 'tile-done' : ''} ${broken ? 'tile-bad' : ''} ${open ? 'tile-open' : ''}">
      <button class="tile-face" data-pick="${spec.kind}" aria-expanded="${open}">
        <span class="tile-icon" aria-hidden="true">${spec.icon}</span>
        <span class="tile-text">
          <span class="tile-title">${esc(spec.title)}</span>
          <span class="tile-hint">${
            have
              ? fileSummary(spec.kind, entry)
              : broken
                ? esc(entry.sniffError.message)
                : esc(spec.hint)
          }</span>
          ${have ? `<span class="tile-file">${bdi(entry.resolved.name)}</span>` : ''}
        </span>
        <span class="chip ${have ? 'chip-ok' : broken ? 'chip-warn' : 'chip-miss'}">
          ${have ? '✓ נטען' : broken ? 'פורמט שגוי' : 'בחר קובץ'}
        </span>
      </button>
      ${open ? picker(spec, state) : ''}
    </div>`;
}

function picker(spec, state) {
  const list = state.downloads;
  if (!list) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  // Most-likely matches first, but everything stays reachable: the guess is
  // based on the filename, which is exactly what drifts month to month.
  const matching = list.items.filter((i) => i.guess === spec.kind);
  const others = list.items.filter((i) => i.guess !== spec.kind);

  const row = (item) => `
    <button class="dl-row" data-take="${esc(item.name)}" data-kind="${spec.kind}">
      <span class="dl-name">${bdi(item.name)}</span>
      <span class="faint num">${esc(item.mtime.slice(0, 10).split('-').reverse().join('/'))}</span>
    </button>`;

  return `
    <div class="tile-body">
      <div class="faint" style="margin-block-end:6px">
        מתיקיית ההורדות: <code>${esc(list.path)}</code>
      </div>
      ${
        list.items.length
          ? `${matching.map(row).join('')}
             ${
               others.length
                 ? `<details style="margin-block-start:6px">
                      <summary class="faint">הצג את שאר הקבצים (${others.length})</summary>
                      ${others.map(row).join('')}
                    </details>`
                 : ''
             }`
          : '<div class="faint">לא נמצאו קבצי CSV או XLSX בתיקיית ההורדות.</div>'
      }
      <label class="btn btn-sm filebtn" style="margin-block-start:10px">
        <input type="file" accept=".xlsx,.csv" data-kind="${spec.kind}">
        בחר מתיקייה אחרת
      </label>
    </div>`;
}

export function render(state) {
  const files = state.files;
  if (!files) return '<div class="spinner" role="status" aria-label="טוען"></div>';

  // The dictionary already exists and keeps growing: no square for it.
  const visible = SQUARES.filter(
    (s) => s.kind !== 'dictionary' || !files.kinds.dictionary.resolved
  );
  const dict = files.kinds.dictionary;

  return `
    <div class="stack">
      <p class="muted">העלה את הקבצים של החודש. לחיצה על ריבוע פותחת את תיקיית ההורדות.</p>

      <div class="tiles">
        ${visible.map((spec) => square(spec, files.kinds[spec.kind], state)).join('')}
      </div>

      ${
        dict.resolved
          ? `<div class="card pad-sm spread">
               <div>
                 <div class="card-title">📖 מילון קטגוריות</div>
                 <div class="faint">${fileSummary('dictionary', dict)} · מתעדכן אוטומטית</div>
               </div>
               <button class="btn btn-sm" id="edit-dict">ערוך</button>
             </div>`
          : ''
      }

      ${
        state.loadError
          ? `<div class="banner banner-bad">
               <div>${esc(state.loadError.message)}</div>
               ${state.loadError.hint ? `<div class="faint" style="margin-block-start:4px">${esc(state.loadError.hint)}</div>` : ''}
             </div>`
          : ''
      }
    </div>`;
}

export function bottom(state) {
  const files = state.files;
  const ready =
    files && files.kinds.dictionary.resolved && files.kinds.bank.resolved && files.kinds.credit.resolved;
  return `
    <div class="bottombar">
      <button class="btn btn-primary" id="do-parse" ${ready ? '' : 'disabled'}>
        ${state.parsing ? 'טוען…' : 'המשך לבחירת תאריכים'}
      </button>
    </div>`;
}

export async function refresh() {
  try {
    set({ files: await api.files(), loadError: null });
  } catch (error) {
    errorToast(error);
  }
}

async function loadDownloads() {
  try {
    set({ downloads: await api.downloads() });
  } catch (error) {
    set({ downloads: { path: '', items: [] } });
    errorToast(error);
  }
}

export function mount(root) {
  root.addEventListener('change', async (event) => {
    const input = event.target.closest('input[type="file"][data-kind]');
    if (!input || !input.files?.length) return;
    try {
      set({ parsing: true });
      const result = await api.upload(input.files[0], input.dataset.kind);
      toast(`נטען: ${result.name}`);
      set({ pickerFor: null });
      await refresh();
    } catch (error) {
      set({ loadError: error });
      errorToast(error);
    } finally {
      set({ parsing: false });
    }
  });

  root.addEventListener('click', async (event) => {
    if (event.target.closest('#edit-dict')) return navigate('/dictionary');

    const face = event.target.closest('[data-pick]');
    if (face) {
      const kind = face.dataset.pick;
      const next = get().pickerFor === kind ? null : kind;
      set({ pickerFor: next });
      if (next && !get().downloads) await loadDownloads();
      return;
    }

    const take = event.target.closest('[data-take]');
    if (take) {
      try {
        set({ parsing: true });
        const result = await api.takeFromDownloads(take.dataset.kind, take.dataset.take);
        set({ pickerFor: null });
        await refresh();
        toast(
          result.archived?.length
            ? `נטען: ${result.name} · הקובץ הקודם הועבר לארכיון`
            : `נטען: ${result.name}`
        );
      } catch (error) {
        set({ loadError: error });
        errorToast(error);
      } finally {
        set({ parsing: false });
      }
    }
  });
}

export async function doParse() {
  const state = get();
  set({ parsing: true, loadError: null });
  try {
    const parsed = await api.parse({ files: state.fileOverrides || {}, force: true });
    set({
      parsed,
      cycles: parsed.cycles,
      cycle: parsed.selected_cycle,
      categories: parsed.categories,
      categoryOrder: parsed.category_order || parsed.categories,
      warnings: parsed.warnings || [],
      parsing: false,
    });
    navigate('/range');
  } catch (error) {
    set({ parsing: false, loadError: error });
    errorToast(error);
  }
}
