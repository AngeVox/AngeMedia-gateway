import { el } from './dom.js';
import { button } from './buttons.js';
import { select } from './forms.js';
import { actionPolicyText } from '../lib/assistant-action-copy.js';
import { t } from '../i18n.js';
import { catalogModelChoices } from '../lib/assistant-model-selection.js';

export function assistantModelChoice({ api, isCurrent, onChange }) {
  let selected = null, opened = false, epoch = 0, options = [], busy = false, pending = null;
  const toggle = button(t('assistantChat.modelAutomatic'), { size: 'sm', onClick: open });
  toggle.setAttribute('aria-expanded', 'false');
  toggle.setAttribute('aria-controls', 'assistant-model-picker');
  const details = el('p', { class: 'card-subtitle assistant-model-current', hidden: true, role: 'status' });
  const picker = select([], { ariaLabel: t('assistantChat.modelSelect'), disabled: true, onchange: choose });
  const help = el('p', { class: 'card-subtitle' }, t('assistantChat.modelHelp'));
  const status = el('p', { class: 'card-subtitle', role: 'status' });
  const body = el('div', { id: 'assistant-model-picker', class: 'assistant-model-picker', hidden: true }, picker, help, status);
  const node = el('div', { class: 'assistant-model-choice', hidden: true }, toggle, details, body);
  function collapse() {
    opened = false; body.hidden = true; toggle.setAttribute('aria-expanded', 'false');
  }
  function reset() {
    selected = null; epoch += 1; options = []; picker.disabled = true;
    picker.textContent = ''; status.textContent = ''; collapse(); display();
  }
  function display() {
    const label = pending?.modelSelectionLabel || pending?.modelSelection?.catalog_id || selected?.label;
    details.hidden = !label;
    details.textContent = label ? (pending
      ? t('assistantChat.modelPending').replace('{model}', label)
      : [label, t(selected.availability), actionPolicyText('billing', selected.billing)].join(' · ')) : '';
    toggle.textContent = label ? t('assistantChat.modelSelected') : t('assistantChat.modelAutomatic');
  }
  async function open() {
    if (busy || pending || !isCurrent()) return;
    if (opened) { collapse(); return; }
    opened = true; body.hidden = false; toggle.setAttribute('aria-expanded', 'true');
    if (selected && options.length) { picker.disabled = false; return; }
    options = [];
    picker.disabled = true; status.textContent = t('assistantChat.modelLoading');
    const request = ++epoch;
    try {
      const result = await api.get('/admin/catalog');
      if (request !== epoch || !isCurrent()) return;
      options = catalogModelChoices(result);
      picker.textContent = '';
      picker.append(el('option', { value: '' }, t('assistantChat.modelAutomatic')));
      for (const row of options) picker.append(el('option', { value: row.selection.catalog_id },
        row.label + ' · ' + t(row.availability)));
      picker.value = selected?.selection.catalog_id || '';
      picker.disabled = busy || !!pending;
      status.textContent = options.length ? '' : t('assistantChat.modelUnavailable');
    } catch (_) {
      if (request !== epoch || !isCurrent()) return;
      selected = null; options = []; picker.textContent = ''; picker.disabled = true;
      status.textContent = t('assistantChat.modelUnavailable'); onChange();
    }
  }
  function choose() {
    if (picker.disabled || busy || pending || !isCurrent()) return;
    selected = options.find(row => row.selection.catalog_id === picker.value) || null;
    collapse(); onChange(); toggle.focus();
  }
  return {
    node, reset,
    get selection() { return selected?.selection; },
    get label() { return selected?.label; },
    get active() { return !!selected; },
    render({ available, disabled, pendingIntent }) {
      pending = pendingIntent || null; busy = disabled || !available;
      node.hidden = !available;
      toggle.disabled = busy || !!pending;
      if (busy) collapse();
      picker.disabled = busy || !!pending || !options.length;
      display();
    },
  };
}
