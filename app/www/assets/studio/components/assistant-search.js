import { el } from './dom.js';
import { t } from '../i18n.js';
import { toggle } from './forms.js';
import { safeText } from '../lib/security.js';

// Turning on search explicitly authorizes sending this turn's short question to the configured service.
export function assistantSearchComposer({ getPrompt, onChange }) {
  const control = toggle(t('assistantChat.webSearch'), { role: 'switch', ariaLabel: t('assistantChat.webSearch'),
    'aria-describedby': 'assistant-search-hint' });
  const checked = control.querySelector('input');
  const hint = el('p', { id: 'assistant-search-hint', class: 'card-subtitle', hidden: true });
  const node = el('div', { class: 'assistant-search-composer', hidden: true }, control, hint);
  const question = () => getPrompt().trim();
  const valid = () => !checked.checked || (!!question() && question().length <= 300);
  function reset() { checked.checked = false; hint.hidden = true; }
  checked.addEventListener('change', onChange);
  return {
    node, reset,
    get active() { return checked.checked; },
    get query() { return checked.checked ? question() : undefined; },
    get valid() { return valid(); },
    render({ available, disabled }) {
      node.hidden = !available;
      if (!available && checked.checked) reset();
      checked.disabled = disabled || !available;
      hint.hidden = !checked.checked;
      hint.textContent = checked.checked && question().length > 300
        ? t('assistantChat.webSearchTooLong') : t('assistantChat.webSearchHint');
    },
  };
}


// Links are explicit navigation only; never fetch pages or render snippets as HTML.
export function safeSearchSourceUrl(value) {
  if (typeof value !== 'string' || !value || value.length > 2048 || /[\s\u0000-\u001f]/.test(value)) return null;
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase().replace(/\.$/, '');
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || url.search || url.hash
        || !host.includes('.') || /^\d+(?:\.\d+)*$/.test(host)
        || /(?:^|\.)(?:localhost|local|internal|lan|home|onion)$/.test(host)) return null;
    return url.href;
  } catch (_) { return null; }
}

const SEARCH_STATUSES = new Set(['ok', 'no_results', 'unavailable', 'timeout', 'rate_limited', 'invalid_response', 'not_used', 'query_blocked', 'already_reserved']);

export function assistantSearchSources(observation, expanded = false) {
  if (!observation || observation.source_kind !== 'external_search_snippets'
      || !SEARCH_STATUSES.has(observation.status)) return null;
  const sources = Array.isArray(observation.sources) ? observation.sources.slice(0, 5).flatMap(source => {
    const url = safeSearchSourceUrl(source?.url);
    if (!url) return [];
    return [{ url, title: safeText(source.title || new URL(url).hostname, 160), snippet: safeText(source.snippet, 450) }];
  }) : [];
  const status = el('p', { class: 'card-subtitle' }, t('assistantChat.webSearchStatus.' + observation.status));
  if (observation.status !== 'ok' || sources.length === 0) return el('div', { class: 'assistant-search-sources' }, status);
  const timestamp = new Date(observation.fetched_at);
  const when = observation.fetched_at && Number.isFinite(timestamp.getTime()) ? timestamp.toLocaleString() : '';
  const list = el('ol', {}, ...sources.map(source => el('li', {},
    el('a', { href: source.url, target: '_blank', rel: 'noopener noreferrer' }, source.title),
    el('span', { class: 'assistant-search-domain' }, new URL(source.url).hostname),
    el('p', {}, source.snippet))));
  return el('details', { class: 'assistant-search-sources', open: expanded },
    el('summary', {}, t('assistantChat.webSearchSources').replace('{count}', sources.length)), status,
    el('p', { class: 'card-subtitle' }, t('assistantChat.webSearchSnippets'), when ? ' · ' + when : ''),
    list);
}

// Only the source cards above can create links. Interpretation never creates navigation, tools or authority.
export function assistantSearchCommentary(observation, interpretation) {
  const n = observation?.status === 'ok' && Array.isArray(observation.sources) ? observation.sources.length : 0;
  const points = interpretation?.points;
  if (!n || !Array.isArray(points) || !points.length || points.length > 3 ||
      !points.every(p => typeof p?.text === 'string' && p.text.length <= 320 && Array.isArray(p.source_ids) &&
        p.source_ids.length && p.source_ids.length <= 3 && p.source_ids.every(i => Number.isInteger(i) && i >= 1 && i <= n))) return null;
  return el('section', { class: 'assistant-search-interpretation' },
    el('strong', {}, t('assistantChat.webSearchInterpretation')),
    ...points.map(p => el('p', {}, p.text + ' [' + p.source_ids.join(', ') + ']')));
}
