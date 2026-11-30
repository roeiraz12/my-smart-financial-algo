/* Hash router. Five screens plus a drill-down and a server-down page. */

const routes = new Map();
let notFound = null;

export function route(pattern, handler) {
  routes.set(pattern, handler);
}

export function setNotFound(handler) {
  notFound = handler;
}

export function parse(hash) {
  const clean = (hash || '').replace(/^#/, '') || '/load';
  const [path, query] = clean.split('?');
  const segments = path.split('/').filter(Boolean);
  const params = Object.fromEntries(new URLSearchParams(query || ''));
  return { path: `/${segments.join('/')}`, segments, params };
}

export function navigate(path, { replace = false } = {}) {
  const target = `#${path}`;
  if (location.hash === target) {
    dispatch();
    return;
  }
  if (replace) location.replace(target);
  else location.hash = target;
}

export function current() {
  return parse(location.hash);
}

export function dispatch() {
  const { path, segments, params } = current();

  // Exact match first.
  if (routes.has(path)) {
    routes.get(path)({ params, segments });
    return;
  }
  // Then one-segment patterns like /summary/:category.
  for (const [pattern, handler] of routes) {
    const parts = pattern.split('/').filter(Boolean);
    if (parts.length !== segments.length) continue;
    const bound = {};
    const matched = parts.every((part, i) => {
      if (part.startsWith(':')) {
        bound[part.slice(1)] = decodeURIComponent(segments[i]);
        return true;
      }
      return part === segments[i];
    });
    if (matched) {
      handler({ params: { ...params, ...bound }, segments });
      return;
    }
  }
  if (notFound) notFound({ params, segments });
}

export function start() {
  window.addEventListener('hashchange', dispatch);
  dispatch();
}
