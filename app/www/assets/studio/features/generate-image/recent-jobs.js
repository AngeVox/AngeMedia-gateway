import { api } from '../../api.js';
import { t } from '../../i18n.js';
import { recentJobCard } from '../../components/recent-job-card.js';
import { el } from '../../components/dom.js';
import { panel } from '../../components/page.js';
import { emptyState, loadingState } from '../../components/states.js';
import { button } from '../../components/buttons.js';

export async function loadRecentImageJobs() {
  const result = await api.get('/jobs?kind=image&limit=4&offset=0');
  if (!Array.isArray(result?.data)) throw new Error('invalid_recent_jobs');
  return result.data;
}

export function recentImagesPanel(isCurrent) {
  const body = el('div', { class: 'panel-body', role: 'region', ariaLabel: t('generateImage.recentImages') },
    loadingState(t('common.loading')));
  const retry = button(t('common.refresh'), { size: 'sm', onClick: reload });
  let request = 0;
  async function reload() {
    if (!isCurrent() || !body.isConnected) return;
    const id = ++request;
    retry.disabled = true;
    try {
      const jobs = await loadRecentImageJobs();
      if (!isCurrent() || request !== id || !body.isConnected) return;
      body.replaceChildren(jobs.length ? el('div', { class: 'recent-strip' }, jobs.map(recentJobCard)) :
        emptyState(t('generateImage.noRecentJobs')));
    } catch (_) {
      if (!isCurrent() || request !== id || !body.isConnected) return;
      body.replaceChildren(el('p', { role: 'status', class: 'field-help' }, t('generateImage.recentUnavailable')));
    } finally {
      if (isCurrent() && id === request) retry.disabled = false;
    }
  }
  return { node: panel({ title: t('generateImage.recentImages'), actions: [retry] }, body), reload };
}
