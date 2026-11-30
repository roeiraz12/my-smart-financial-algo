/* Tiny DOM helpers. No framework. */

/* MANDATORY on every file-derived string. Merchant names in this data contain
 * ASCII double quotes (מרכול הדר בע"מ, טלפון + קופ"ח); interpolated raw into an
 * attribute they break the markup. */
export function esc(value) {
  if (value === null || value === undefined) return '';
  return String(value)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

/* File-derived text goes in <bdi>. The data mixes scripts
 * (CLOUDBOX מאפיית הבוקר, STREAMFLIX, ZOOMIX); <bdi> is a hard
 * bidi boundary so trailing punctuation and adjacent amounts cannot leak. */
export function bdi(value) {
  return `<bdi>${esc(value)}</bdi>`;
}

export function h(html) {
  const tpl = document.createElement('template');
  tpl.innerHTML = html.trim();
  return tpl.content.firstElementChild;
}

export function delegate(root, type, selector, handler) {
  root.addEventListener(type, (event) => {
    const target = event.target.closest(selector);
    if (target && root.contains(target)) handler(event, target);
  });
}

export function on(root, type, handler) {
  root.addEventListener(type, handler);
}

export function cls(...parts) {
  return parts.filter(Boolean).join(' ');
}
