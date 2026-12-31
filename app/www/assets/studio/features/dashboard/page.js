import { providerAvailability, providerInventory } from '../../lib/capabilities.js';
import { api } from '../../api.js';
import { t } from '../../i18n.js';
import { button } from '../../components/buttons.js';
import { el, mount } from '../../components/dom.js';
import { pageHeader, panel, metricCard } from '../../components/page.js';
import { badge, statusBadge } from '../../components/badges.js';
import { emptyState, errorState, loadingState } from '../../components/states.js';
import { recordCleanupModal } from '../../components/record-cleanup.js';
import { formatBytes, formatDate, shortId } from '../../lib/format.js';
import { displayJobErrorCategory, displayJobErrorHint, displayJobProvider } from '../../lib/job-display.js';
import { safeText } from '../../lib/security.js';
import { assetDisplayName, isImageAsset, safeAssetHref } from '../../lib/asset-url.js';
import { layerGroupHref } from '../../components/layer-group.js';
import { recentJobCard } from '../../components/recent-job-card.js';
import { navigate, createRenderScope } from '../../router.js';
import { clearHiddenSince, hideOlderThanNow, isAfterHiddenSince } from '../../lib/local-display-filters.js?v=web-studio-2j';

const RECENT_JOBS_CLEAR_KEY = 'studio_dashboard_recent_jobs_hidden_since';
const RECENT_FAILURES_CLEAR_KEY = 'studio_dashboard_recent_failures_hidden_since';
const RECENT_ASSETS_CLEAR_KEY = 'studio_dashboard_recent_assets_hidden_since';

async function fetchHealth() {
  const res = await fetch('/health', { credentials: 'include' });
  if (!res.ok) throw new Error('health failed');
  return res.json();
}

function dataArray(result) {
  return Array.isArray(result?.data) ? result.data : [];
}

function providerSummaryCard(provider) {
  return el('article', { class: 'provider-row' },
    el('span', { class: 'provider-logo' }, safeText(provider.display_name || provider.name || provider.id || '?', 1).slice(0, 1).toUpperCase()),
    el('div', { class: 'truncate' },
      el('b', { class: 'truncate' }, safeText(provider.display_name || provider.name || provider.id || '-', 80)),
      el('p', { class: 'card-subtitle' }, safeText(provider.default_model || (provider.ui_group?.includes('video') ? t('providers.builtinVideoChannel') : t('providers.builtinImageChannel')), 96)),
    ),
    el('div', { class: 'action-row' },
      badge(t(providerAvailability(provider).reasonKey), providerAvailability(provider).selectable ? 'info' : 'muted'),
    ),
  );
}

function queuePanel(summary, health, session) {
  const counts = summary?.queue?.status_counts || {};
  const kinds = summary?.queue?.kind_counts || {};
  return panel({ title: t('dashboard.queue') },
    el('div', { class: 'queue-box dashboard-status-grid' },
      el('div', { class: 'queue-cell' }, el('span', {}, t('jobs.queued')), el('b', {}, String(counts.queued || 0))),
      el('div', { class: 'queue-cell' }, el('span', {}, t('jobs.running')), el('b', {}, String(counts.running || 0))),
      el('div', { class: 'queue-cell' }, el('span', {}, t('jobs.succeeded')), el('b', {}, String(counts.succeeded || 0))),
      el('div', { class: 'queue-cell' }, el('span', {}, t('jobs.failed')), el('b', {}, String(counts.failed || 0))),
    ),
    el('div', { class: 'dashboard-kind-strip' },
      badge(`${t('jobs.image')} ${kinds.image || 0}`, 'info'),
      badge(`${t('jobs.video')} ${kinds.video || 0}`, 'violet'),
    ),
    el('dl', { class: 'dashboard-system-strip' },
      el('dt', {}, t('dashboard.health')),
      el('dd', {}, health.status === 'ok' ? t('dashboard.ready') : t('dashboard.notConnected')),
      el('dt', {}, t('dashboard.session')),
      el('dd', {}, session.authenticated ? `${t('dashboard.signedIn')} · ${safeText(session.username || '-', 60)}` : t('dashboard.notAuthenticated')),
    ),
  );
}

function storagePanel(summary) {
  const storage = summary.storage || {};
  const disk = storage.media_volume || {};
  const media = storage.media || {};
  const volumes = Array.isArray(storage.volumes) ? storage.volumes : [];
  const percent = Math.max(0, Math.min(100, Number(disk.used_percent || 0)));
  const ring = el('div', { class: 'disk-ring disk-ring-storage' },
    el('strong', {}, `${Math.round(percent)}%`),
  );
  ring.style.setProperty('--disk-used', `${percent}%`);
  return panel({ title: t('dashboard.storage'), actions: [button(t('dashboard.viewDiagnostics'), { size: 'sm', onClick: () => navigate('#/diagnostics') })] },
    el('div', { class: 'disk-card' },
      ring,
      el('div', {},
        el('div', { class: 'eyebrow' }, `${t('dashboard.mediaVolume')} ${safeText(disk.label || '-', 16)}`),
        el('p', { class: 'card-subtitle' }, `${t('dashboard.diskFree')} ${formatBytes(disk.free_bytes)} / ${formatBytes(disk.total_bytes)} · ${volumes.length} ${t('dashboard.volumes')}`),
        el('div', { class: 'storage-kv-grid' },
          el('span', {}, t('dashboard.generatedBytes')),
          el('strong', {}, formatBytes(media.generated_bytes)),
          el('span', {}, t('dashboard.uploadBytes')),
          el('strong', {}, formatBytes(media.uploads_bytes)),
          el('span', {}, t('dashboard.mediaBytes')),
          el('strong', {}, formatBytes(media.total_bytes)),
        ),
      ),
    ),
  );
}

function clearRecentButton(labelKey, storageKey, reload) {
  return button(t(labelKey), {
    size: 'sm',
    onClick: () => {
      hideOlderThanNow(storageKey);
      reload();
    },
  });
}

function restoreRecentButton(storageKey, reload) {
  return button(t('dashboard.restoreHidden'), {
    size: 'sm',
    onClick: () => {
      clearHiddenSince(storageKey);
      reload();
    },
  });
}

function cleanupJobsButton(items, reload) {
  const ids = (items || [])
    .filter((item) => ['succeeded', 'failed', 'canceled'].includes(item?.status))
    .map((item) => item.id || item.job_id)
    .filter(Boolean);
  return button(t('jobs.cleanupAction'), {
    size: 'sm',
    variant: 'danger',
    disabled: !ids.length,
    onClick: () => recordCleanupModal({
      kind: 'jobs', selection: { job_ids: ids },
      onDone: async (_result, isActive) => { if (isActive()) await reload(); },
    }),
  });
}

function recordTools(actions) {
  return el('details', { class: 'dashboard-record-tools' },
    el('summary', { class: 'btn btn-sm' }, t('jobs.recordManagement')),
    el('div', { class: 'dashboard-record-actions' }, actions),
  );
}

function dashboardAssetThumbnail(asset, title) {
  const groupHref = layerGroupHref(asset.layer_group);
  const href = groupHref || (asset.id ? '#/assets/' + encodeURIComponent(asset.id) : '#/assets');
  const frame = el('a', { class: 'dashboard-asset-thumb', href, ariaLabel: title });
  const path = safeAssetHref(asset.url_path);
  const fallback = () => mount(frame, el('span', {}, t(isImageAsset(asset) ? 'assets.image' : 'assets.video')));
  const src = !groupHref && isImageAsset(asset) && /\.(?:png|jpe?g|webp|avif|gif)$/i.test(path)
    ? api.assetUrl(path, { thumbnail: true }) : '';
  if (src) {
    mount(frame, el('img', { src, alt: '', loading: 'lazy', decoding: 'async', onerror: fallback }));
  } else fallback();
  return frame;
}

function recentFailuresPanel(summary, reload) {
  const failures = (Array.isArray(summary?.recent_failed_jobs) ? summary.recent_failed_jobs : [])
    .filter((item) => isAfterHiddenSince(item, RECENT_FAILURES_CLEAR_KEY));
  return panel({
    title: t('dashboard.recentFailures'),
    actions: [
      recordTools([
        clearRecentButton('dashboard.clearRecent', RECENT_FAILURES_CLEAR_KEY, reload),
        cleanupJobsButton(failures, reload),
        restoreRecentButton(RECENT_FAILURES_CLEAR_KEY, reload),
      ]),
      button(t('common.viewMore'), { size: 'sm', onClick: () => navigate('#/jobs') }),
    ],
  },
    el('div', { class: 'panel-body error-list' },
      failures.length ? failures.map((job) => el('article', { class: 'error-row' },
        el('span', {}, formatDate(job.created_at)),
        el('span', { class: 'truncate' }, safeText(displayJobErrorHint(job) || job.error_message || job.prompt || job.id, 120)),
        badge(job.error_category ? displayJobErrorCategory(job.error_category) : t('jobs.failed'), 'danger'),
      )) : emptyState(t('dashboard.noRecentFailures')),
    ),
  );
}

function recentAssetsPanel(summary, reload) {
  const assets = (Array.isArray(summary?.recent_assets) ? summary.recent_assets : [])
    .filter((item) => isAfterHiddenSince(item, RECENT_ASSETS_CLEAR_KEY));
  return panel({
    title: t('dashboard.recentAssets'),
    actions: [
      recordTools([
        clearRecentButton('dashboard.clearRecent', RECENT_ASSETS_CLEAR_KEY, reload),
        restoreRecentButton(RECENT_ASSETS_CLEAR_KEY, reload),
      ]),
      button(t('common.viewMore'), { size: 'sm', onClick: () => navigate('#/assets') }),
    ],
  },
    el('div', { class: 'panel-body dashboard-asset-list' },
      assets.length ? assets.map((asset) => {
        const title = safeText(assetDisplayName(asset), 72);
        return el('article', { class: 'dashboard-asset-row' },
          dashboardAssetThumbnail(asset, title),
          el('div', { class: 'dashboard-asset-info' },
            el('strong', { class: 'truncate', title }, title),
          el('p', { class: 'card-subtitle' },
            `${t(isImageAsset(asset) ? 'assets.image' : 'assets.video')} · ${safeText(displayJobProvider(asset.provider) || '-', 72)}`,
          ),
          el('p', { class: 'card-subtitle' }, formatDate(asset.created_at),
          ),
        ),
        el('div', { class: 'action-row' },
          asset.job?.status ? statusBadge(asset.job.status, t(`jobs.${asset.job.status}`)) : badge(t(asset.source === 'upload' ? 'assets.upload' : 'assets.legacy'), 'muted'),
          button(t('dashboard.reviewAssets'), { size: 'sm', onClick: () => navigate('#/assets') }),
        ),
      );
      }) : emptyState(t('dashboard.noRecentAssets')),
    ),
  );
}

export async function render() {
  const content = document.getElementById('content');
  const scope = createRenderScope(content);
  const reload = () => { if (scope.isActive()) return render(); };
  mount(content,
    pageHeader({
      kicker: t('dashboard.kicker'),
      title: t('dashboard.title'),
      subtitle: t('dashboard.subtitle'),
      actions: [
        button(t('dashboard.generateImageCta'), { variant: 'primary', onClick: () => navigate('#/generate/image') }),
        button(t('dashboard.reviewAssets'), { onClick: () => navigate('#/assets') }),
      ],
    }),
    loadingState(t('common.loading')),
  );

  try {
    const [health, session, summaryResult, providersResult, keysResult, catalog] = await Promise.all([
      fetchHealth().catch(() => ({ status: 'error' })),
      api.get('/admin/session').catch(() => ({ authenticated: false })),
      api.get('/admin/dashboard/summary').catch(() => ({ data: {} })),
      api.get('/admin/providers').catch(() => null),
      api.get('/admin/gateway-keys').catch(() => ({ data: [] })),
      api.get('/admin/catalog').catch(() => null),
    ]);
    if (!scope.isActive()) return;

    const summary = summaryResult?.data || {};
    const jobs = (Array.isArray(summary.recent_jobs) ? summary.recent_jobs : [])
      .filter((item) => isAfterHiddenSince(item, RECENT_JOBS_CLEAR_KEY));
    const assetCounts = summary.assets || {};
    const queue = summary.queue || {};
    const customProviders = dataArray(providersResult);
    const providers = providerInventory(catalog, customProviders);
    const providerDataComplete = Array.isArray(catalog?.providers) && Array.isArray(providersResult?.data)
      && providers.every((provider) => providerAvailability(provider).reasonKey !== 'availability.unknown');
    const builtinCount = providers.length - customProviders.length;
    const configuredCount = providers.filter((provider) => providerAvailability(provider).selectable).length;
    const keys = dataArray(keysResult).filter((item) => !item.revoked_at);
    const failedCount = queue.status_counts?.failed || 0;

    mount(content,
      pageHeader({
        kicker: t('dashboard.kicker'),
        title: t('dashboard.title'),
        subtitle: t('dashboard.subtitle'),
        actions: [
          button(t('dashboard.generateImageCta'), { variant: 'primary', onClick: () => navigate('#/generate/image') }),
          button(t('dashboard.reviewAssets'), { onClick: () => navigate('#/assets') }),
        ],
      }),
      el('div', { class: 'metric-grid dashboard-overview' },
        metricCard({ label: t('dashboard.assets'), value: String(assetCounts.total || 0), meta: `${assetCounts.image || 0} ${t('assets.image')} · ${assetCounts.video || 0} ${t('assets.video')}`, tone: 'violet', icon: '▧' }),
        metricCard({ label: t('diagnostics.queueActive'), value: String(queue.active_total || 0), meta: `${failedCount} ${t('dashboard.failedJobs')}`, tone: 'gold', icon: '▤' }),
        metricCard({ label: t('dashboard.providers'), value: providerDataComplete ? String(providers.length) : '—', meta: providerDataComplete ? t('availability.counts').replace('{builtin}', String(builtinCount)).replace('{custom}', String(customProviders.length)).replace('{configured}', String(configuredCount)) + ` · ${keys.length} ${t('dashboard.activeKeys')}` : t('availability.incomplete'), tone: 'teal', icon: '✣' }),
      ),
      el('div', { class: 'dashboard-grid' },
        el('div', { class: 'dashboard-work' },
          recentAssetsPanel(summary, reload),
          panel({
            title: t('dashboard.recentJobs'),
            actions: [
              recordTools([
                clearRecentButton('dashboard.clearRecent', RECENT_JOBS_CLEAR_KEY, reload),
                cleanupJobsButton(jobs, reload),
                restoreRecentButton(RECENT_JOBS_CLEAR_KEY, reload),
              ]),
              button(t('common.viewMore'), { size: 'sm', onClick: () => navigate('#/jobs') }),
            ],
          },
            el('div', { class: 'panel-body' },
              jobs.length ? el('div', { class: 'recent-strip' }, jobs.slice(0, 4).map(recentJobCard)) :
                emptyState(t('jobs.empty')),
            ),
          ),
          recentFailuresPanel(summary, reload),
        ),
        el('aside', { class: 'side-stack' },
          queuePanel(summary, health, session),
          storagePanel(summary),
          panel({
            title: t('dashboard.providerSummary'),
            actions: [button(t('common.viewMore'), { size: 'sm', onClick: () => navigate('#/providers') })],
          },
            el('div', { class: 'panel-body provider-summary' },
              !providerDataComplete ? errorState(t('availability.incomplete')) : providers.length ? providers.slice(0, 4).map(providerSummaryCard) : emptyState(t('dashboard.noProviders')),
            ),
          ),
        ),
      ),
    );
  } catch (_) {
    if (!scope.isActive()) return;
    mount(content,
      pageHeader({ kicker: t('dashboard.kicker'), title: t('dashboard.title'), subtitle: t('dashboard.subtitle') }),
      errorState(t('dashboard.loadFailed')),
    );
  }
}
