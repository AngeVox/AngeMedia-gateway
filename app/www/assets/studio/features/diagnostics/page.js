import { api } from '../../api.js';
import { t } from '../../i18n.js';
import { badge, statusBadge } from '../../components/badges.js';
import { button } from '../../components/buttons.js';
import { el, mount } from '../../components/dom.js';
import { select, field } from '../../components/forms.js';
import { recordCleanupModal } from '../../components/record-cleanup.js';
import { pageHeader, panel, metricCard } from '../../components/page.js';
import { emptyState, errorState, loadingState } from '../../components/states.js';
import { toast } from '../../components/toast.js';
import { formatDate, shortId } from '../../lib/format.js';
import { displayJobErrorCategory, displayJobErrorHint } from '../../lib/job-display.js';
import { safeText } from '../../lib/security.js';
import { navigate, createRenderScope } from '../../router.js';

function data(result) {
  return result?.data && typeof result.data === 'object' ? result.data : {};
}

function countValue(map, key) {
  return Number(map?.[key] || 0);
}

function safeBadge(value, tone = 'muted') {
  return badge(safeText(value || '-', 80), tone);
}

function compactMeta(items) {
  return el('div', { class: 'diagnostics-kv-list' }, items.map((item) =>
    el('div', { class: 'diagnostics-kv' },
      el('span', {}, item.label),
      el('strong', {}, safeText(item.value, item.limit || 96)),
    ),
  ));
}

function statusSummary(statusCounts) {
  return [
    `${t('jobs.queued')} ${countValue(statusCounts, 'queued')}`,
    `${t('jobs.running')} ${countValue(statusCounts, 'running')}`,
    `${t('jobs.succeeded')} ${countValue(statusCounts, 'succeeded')}`,
    `${t('jobs.failed')} ${countValue(statusCounts, 'failed')}`,
  ].join(' · ');
}

function providerList(items) {
  if (!Array.isArray(items) || !items.length) return emptyState(t('diagnostics.noProviders'));
  return el('div', { class: 'diagnostics-list' }, items.slice(0, 12).map((item) =>
    el('article', { class: 'diagnostics-row' },
      el('div', { class: 'truncate' },
        el('strong', {}, safeText(item.name || item.id || '-', 80)),
        el('p', { class: 'card-subtitle truncate' }, safeText(item.default_model || item.provider_type || '-', 96)),
      ),
      safeBadge(item.enabled ? t('providers.enabled') : t('providers.disabled'), item.enabled ? 'success' : 'muted'),
    ),
  ));
}

function directoryStatus(item) {
  if (!item || item.exists == null) return t('diagnostics.unknown');
  if (!item.exists) return t('diagnostics.missing');
  if (item.is_directory === false) return t('diagnostics.notDirectory');
  return item.is_directory === true ? t('diagnostics.directoryPresent') : t('diagnostics.unknown');
}

function failedJobs(items) {
  if (!Array.isArray(items) || !items.length) return emptyState(t('diagnostics.noFailedJobs'));
  return el('div', { class: 'diagnostics-list' }, items.slice(0, 6).map((job) =>
    el('article', { class: 'diagnostics-row diagnostics-failure-row' },
      el('div', { class: 'truncate' },
        el('strong', {}, `${safeText(job.kind || '-', 24)} · ${shortId(job.id)}`),
        el('p', { class: 'card-subtitle truncate' }, safeText(displayJobErrorHint(job) || job.error_message || '-', 180)),
      ),
      el('div', { class: 'action-row diagnostics-row-actions' },
        job.error_category ? safeBadge(displayJobErrorCategory(job.error_category), 'danger') : null,
        button(t('jobs.detail'), {
          size: 'sm',
          onClick: () => {
            sessionStorage.setItem('studio_open_job_id', job.id);
            navigate('#/jobs');
          },
        }),
      ),
    ),
  ));
}

function dispatchErrors(dispatches) {
  const items = Array.isArray(dispatches?.recent_errors) ? dispatches.recent_errors : [];
  if (!items.length) return emptyState(t('diagnostics.noDispatchErrors'));
  return el('div', { class: 'diagnostics-list' }, items.map((item) =>
    el('article', { class: 'diagnostics-row diagnostics-failure-row' },
      el('div', { class: 'truncate' },
        el('strong', {}, `${safeText(item.status || '-', 32)} · ${shortId(item.job_id || item.id)}`),
        el('p', { class: 'card-subtitle truncate' }, safeText(item.last_error || '-', 180)),
      ),
      el('span', { class: 'card-subtitle' }, formatDate(item.updated_at)),
    ),
  ));
}

function maintenanceSummary(summary, reload) {
  const maintenance = summary.maintenance || {};
  const jobs = maintenance.jobs || {};
  const assistant = maintenance.assistant || {};
  const cleanableTotal = Number(jobs.jobs || 0) + Number(assistant.sessions || 0);
  const batch = select([50,100,250,500].map((value) => ({value, label: String(value)})), {value: 500});
  const cleanup = () => recordCleanupModal({
    kind: 'retention', selection: { older_than_days: 30, limit: Number(batch.value) },
    onDone: async (result, isActive) => {
      if (!isActive()) return;
      const deleted = result?.data?.deleted || {};
      toast(`${t('diagnostics.retentionCleanDone')} ${Number(deleted.deleted_jobs || 0)} / ${Number(deleted.deleted_assistant_sessions || 0)}`, 'success');
      await reload();
    },
  });
  return el('div', { class: 'diagnostics-maintenance' },
    compactMeta([
      { label: t('diagnostics.retentionWindow'), value: `${maintenance.older_than_days || 30} ${t('diagnostics.days')}` },
      { label: t('diagnostics.retentionJobs'), value: String(jobs.jobs || 0) },
      { label: t('diagnostics.retentionJobEvents'), value: String(Number(jobs.events || 0) + Number(jobs.attempts || 0) + Number(jobs.dispatches || 0)) },
      { label: t('diagnostics.retentionAssistantSessions'), value: String(assistant.sessions || 0) },
      { label: t('diagnostics.retentionMediaDeleted'), value: String(maintenance.media_files_deleted || 0) },
    ]),
    field(t('cleanup.batchLimit'), batch),
    el('div', { class: 'action-row' },
      button(t('diagnostics.retentionCleanAction'), {
        variant: 'danger',
        onClick: cleanup,
        disabled: cleanableTotal <= 0,
      }),
    ),
  );
}

function diagnosticPanel(options, ...children) {
  return panel(options, el('div', { class: 'panel-body form-stack' }, ...children));
}

function renderDiagnostics(content, summary, reload) {
  const queue = summary.queue || {};
  const statusCounts = queue.status_counts || {};
  const providerSummary = summary.providers || {};
  const customProviders = Array.isArray(providerSummary.custom_providers) ? providerSummary.custom_providers : [];
  const custom = providerSummary.custom || {};

  mount(content,
    pageHeader({
      kicker: t('diagnostics.kicker'),
      title: t('diagnostics.title'),
      subtitle: t('diagnostics.subtitle'),
      actions: [
        button(t('common.refresh'), { onClick: reload }),
        button(t('diagnostics.viewJobs'), { onClick: () => navigate('#/jobs') }),
        button(t('diagnostics.viewProviders'), { onClick: () => navigate('#/providers') }),
      ],
    }),
    el('div', { class: 'metric-grid' },
      metricCard({
        label: t('diagnostics.health'),
        value: t(`diagnostics.${summary.health?.status || 'unknown'}`),
        meta: t('diagnostics.safeSummary'),
        tone: summary.health?.status === 'ok' ? 'teal' : 'gold',
      }),
      metricCard({
        label: t('diagnostics.queueActive'),
        value: String(queue.active_total || 0),
        meta: safeText(queue.backend || '-', 40),
        tone: 'blue',
      }),
      metricCard({
        label: t('diagnostics.failedJobs'),
        value: String(countValue(statusCounts, 'failed')),
        meta: t('diagnostics.recentWindow'),
        tone: 'gold',
      }),
      metricCard({
        label: t('diagnostics.customProviders'),
        value: String(custom.total || 0),
        meta: `${custom.enabled || 0} ${t('providers.enabled')}`,
        tone: 'violet',
      }),
    ),
    el('div', { class: 'diagnostics-grid' },
      diagnosticPanel({ title: t('diagnostics.runtime'), className: 'diagnostics-section' },
        compactMeta([
          { label: t('diagnostics.app'), value: safeText(summary.runtime?.app || '-', 80) },
          { label: t('diagnostics.version'), value: safeText(summary.runtime?.version || '-', 40) },
          { label: t('diagnostics.health'), value: summary.health?.status ? t(`diagnostics.${summary.health.status}`) : '-' },
          { label: t('diagnostics.summary'), value: t('diagnostics.safeSummary') },
        ]),
      ),
      diagnosticPanel({ title: t('diagnostics.queue'), className: 'diagnostics-section' },
        compactMeta([
          { label: t('diagnostics.backend'), value: safeText(queue.backend || '-', 48) },
          { label: t('diagnostics.taskQueue'), value: safeText(queue.task_queue || '-', 64) },
          {
            label: queue.backend === 'local' ? t('diagnostics.execution') : t('diagnostics.broker'),
            value: queue.backend === 'local'
              ? t('diagnostics.localExecution')
              : (queue.enabled === false ? t('diagnostics.disabled') : (queue.healthy === true ? t('diagnostics.connected') : t('diagnostics.notConnected'))),
          },
          { label: t('jobs.status'), value: statusSummary(statusCounts) },
        ]),
      ),
      diagnosticPanel({ title: t('diagnostics.storage'), className: 'diagnostics-section' },
        compactMeta([
          { label: t('diagnostics.database'), value: t(`diagnostics.${summary.database?.state || 'unknown'}`) },
          { label: t('diagnostics.generated'), value: directoryStatus(summary.media?.generated) },
          { label: t('diagnostics.uploads'), value: directoryStatus(summary.media?.uploads) },
          { label: t('diagnostics.generatedUrl'), value: summary.media?.generated_url?.prefix || '-', limit: 512 },
        ]),
        ['local', 'invalid'].includes(summary.media?.generated_url?.scope)
          ? el('p', { class: 'field-help' }, t(`diagnostics.generatedUrl.${summary.media.generated_url.scope}`)) : null,
      ),
      diagnosticPanel({ title: t('diagnostics.providers'), className: 'diagnostics-section' },
        el('div', { class: 'diagnostics-chip-row' },
          safeBadge(`${t('diagnostics.builtinProviders')} ${(providerSummary.builtin || []).length}`, 'info'),
          safeBadge(`${t('diagnostics.customProviders')} ${custom.total || 0}`, 'violet'),
        ),
        providerList(customProviders),
      ),
      diagnosticPanel({ title: t('diagnostics.recentFailedJobs'), className: 'diagnostics-section diagnostics-section-wide' },
        failedJobs(summary.recent_failed_jobs),
      ),
      diagnosticPanel({ title: t('diagnostics.dispatches'), className: 'diagnostics-section diagnostics-section-wide' },
        el('div', { class: 'diagnostics-chip-row' },
          Object.entries(summary.dispatches?.status_counts || {}).map(([key, value]) => statusBadge(key, `${safeText(key, 32)} ${value}`)),
        ),
        dispatchErrors(summary.dispatches),
      ),
      diagnosticPanel({ title: t('diagnostics.maintenance'), className: 'diagnostics-section diagnostics-section-wide' },
        maintenanceSummary(summary, reload),
      ),
    ),
  );
}

export async function render() {
  const content = document.getElementById('content');
  const scope = createRenderScope(content);

  async function reload() {
    if (!scope.isActive()) return;
    const current = scope.nextRequest();
    mount(content, loadingState(t('diagnostics.loading')));
    try {
      const result = await api.get('/admin/diagnostics/summary');
      if (!current()) return;
      renderDiagnostics(content, data(result), reload);
    } catch (_) {
      if (!current()) return;
      mount(content,
        pageHeader({ kicker: t('diagnostics.kicker'), title: t('diagnostics.title'), subtitle: t('diagnostics.subtitle') }),
        errorState(t('diagnostics.error')),
      );
    }
  }

  await reload();
}
