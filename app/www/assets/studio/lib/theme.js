const THEME_KEY = 'studio_theme';
const LAYOUT_KEY = 'studio_layout';
const THEMES = ['dark', 'light'];
const LAYOUTS = ['modern', 'classic'];
let currentTheme = 'dark';
let currentLayout = 'modern';

function read(key) {
  try { return localStorage.getItem(key); }
  catch (_) { return null; }
}
function save(key, value) {
  try { localStorage.setItem(key, value); }
  catch (_) { /* Non-sensitive visual preferences must not block usage. */ }
}

export function applyTheme(theme) {
  currentTheme = THEMES.includes(theme) ? theme : 'dark';
  document.documentElement.dataset.theme = currentTheme;
  return currentTheme;
}

export function initTheme() {
  return applyTheme(read(THEME_KEY) || document.documentElement.dataset.theme || 'dark');
}

export function initLayout() {
  const stored = read(LAYOUT_KEY);
  // An explicit pre-upgrade appearance preference is a conservative signal
  // for old users. It is not a fingerprint and does not identify an account.
  // Persist once, before a new user's theme choice can trigger migration.
  const defaultLayout = THEMES.includes(read(THEME_KEY)) ? 'classic' : 'modern';
  currentLayout = LAYOUTS.includes(stored) ? stored : defaultLayout;
  document.documentElement.dataset.layout = currentLayout;
  if (stored !== currentLayout) save(LAYOUT_KEY, currentLayout);
  return currentLayout;
}

export function getTheme() { return currentTheme; }
export function getLayout() { return currentLayout; }

export function setTheme(theme) {
  const next = applyTheme(theme);
  save(THEME_KEY, next);
  return next;
}

export function toggleTheme() {
  return setTheme(currentTheme === 'dark' ? 'light' : 'dark');
}

export function setLayout(layout) {
  if (!LAYOUTS.includes(layout) || layout === currentLayout) return currentLayout;
  currentLayout = layout;
  document.documentElement.dataset.layout = layout;
  save(LAYOUT_KEY, layout);
  document.dispatchEvent(new CustomEvent('studio-layout-change', { detail: layout }));
  return layout;
}
