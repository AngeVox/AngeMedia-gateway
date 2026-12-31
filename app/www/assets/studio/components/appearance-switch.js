import { t } from '../i18n.js';
import { el } from './dom.js';
import { getTheme, getLayout, setTheme, setLayout } from '../lib/theme.js';

function options(name, title, entries, selected, select) {
  return el('fieldset', { class: 'appearance-options' },
    el('legend', {}, title),
    entries.map(([value, key]) => el('label', { class: 'appearance-choice' },
      el('input', {
        type: 'radio', name, value, checked: value === selected,
        onchange: event => { if (event.target.checked) select(value); },
      }),
      el('span', {}, t(key)),
    )),
  );
}

export function appearanceSwitch() {
  const summary = el('summary', { class: 'top-action appearance-summary' },
    el('span', { class: 'top-action-label' }, t('topbar.theme')),
  );
  const menu = el('details', { class: 'appearance-switch' }, summary,
    el('div', { class: 'appearance-menu' },
      options('studio-layout', t('appearance.layout'), [
        ['modern', 'appearance.modern'], ['classic', 'appearance.classic'],
      ], getLayout(), setLayout),
      options('studio-theme', t('appearance.scheme'), [
        ['light', 'theme.toLight'], ['dark', 'theme.toDark'],
      ], getTheme(), setTheme),
    ),
  );
  // Capture outside clicks even when another toolbar menu stops bubbling.
  document.addEventListener('click', event => {
    if (menu.open && !menu.contains(event.target)) menu.open = false;
  }, { capture: true });
  menu.addEventListener('focusout', event => {
    if (event.relatedTarget && !menu.contains(event.relatedTarget)) menu.open = false;
  });
  document.addEventListener('keydown', event => {
    if (!menu.open || event.key !== 'Escape') return;
    const returnFocus = menu.contains(document.activeElement);
    menu.open = false;
    if (returnFocus) summary.focus();
  });
  return menu;
}
