import { t } from '../i18n.js';
import { linkButton } from './buttons.js';
import { el, mount } from './dom.js';
import { stopJobResultTracker } from './job-result-tracker.js?v=web-studio-2j';

// A restored tab may have missed the POST receipt. Do not infer success, failure or a safe retry.
export function renderUnconfirmedSubmission(target) {
  stopJobResultTracker(target);
  mount(target, el('div', { class: 'state' },
    el('p', { class: 'state-title' }, t('creation.receiptUnknown')),
    el('p', { class: 'state-copy' }, t('creation.checkBeforeRetry')),
    linkButton(t('nav.jobs'), '#/jobs', { size: 'sm' }),
  ));
}
