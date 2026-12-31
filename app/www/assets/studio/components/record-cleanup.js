import { api } from '../api.js';
import { captureSessionScope } from '../auth.js';
import { t } from '../i18n.js';
import { el } from './dom.js';
import { toast } from './toast.js';
import { doubleConfirmModal } from './modal.js?v=web-studio-2j';

const paths = {
  jobs: ['/admin/jobs/cleanup/preview', '/admin/jobs/cleanup', '/admin/jobs/cleanup/cancel'],
  retention: ['/admin/maintenance/retention/preview', '/admin/maintenance/retention/clean', '/admin/maintenance/retention/cancel'],
};
const csrfHeaders = (preview) => ({ 'X-AngeMedia-Action-CSRF': preview.csrf });

const errorCodes = new Set(['cleanup_preview_unavailable','cleanup_scope_changed','cleanup_active_conversation',
  'cleanup_confirmation_required','cleanup_empty_selection','cleanup_scope_too_large','cleanup_busy']);
// These specific business rejections happen before a commit. Other failures
// (including transport/proxy errors) cannot tell us whether a write happened.
function canPreviewAgain(error) {
  const code = error?.safe?.code;
  return (error?.status === 409 && errorCodes.has(code) && code !== 'cleanup_busy')
    || (error?.status === 503 && code === 'cleanup_busy');
}

async function cleanupRequest(...args) {
  try { return await api.post(...args); }
  catch (error) {
    if (errorCodes.has(error?.safe?.code)) error.safe.message = t('cleanup.' + error.safe.code);
    throw error;
  }
}

function targets(title, ids) {
  if (!ids?.length) return el('p', {}, title + ': 0');
  return el('details', {},
    el('summary', {}, title + ': ' + ids.length),
    el('pre', { style: 'white-space: pre-wrap; overflow-wrap: anywhere; max-height: 12em; overflow-y: auto' }, ids.join('\n')),
  );
}

function describe(preview) {
  const p = preview.data;
  const summary = (values, keys) => keys.map((key) => t('cleanup.' + key) + ': ' + Number(values?.[key] || 0)).join(' · ');
  return el('div', { class: 'field-help' },
    el('p', {}, t('cleanup.frozen') + ' ' + new Date(p.expires_at * 1000).toLocaleTimeString()),
    p.cutoff ? el('p', {}, t('cleanup.cutoff') + ': ' + p.cutoff) : null,
    targets(t('cleanup.jobs'), p.job_ids),
    el('p', {}, summary(p.jobs, ['events','attempts','dispatches','assets_to_unlink','generations_to_unlink','execution_grants','catalog_holds','pollinations_receipts'])),
    targets(t('cleanup.sessions'), p.session_ids),
    el('p', {}, summary(p.assistant, ['messages','runs','run_events','leases','owners','actions_to_detach','revisions_to_clear'])),
    el('p', {}, t('cleanup.noMedia')),
  );
}

export function recordCleanupModal({kind, selection, onDone}) {
  const [previewPath, confirmPath, cancelPath] = paths[kind];
  const retention = kind === 'retention';
  const confirmText = t(retention ? 'diagnostics.retentionConfirmText' : 'jobs.cleanupConfirmText');
  const sameSession = captureSessionScope();
  return doubleConfirmModal({
    title: t(retention ? 'diagnostics.retentionCleanTitle' : 'jobs.cleanupTitle'),
    message: t(retention ? 'diagnostics.retentionCleanMessage' : 'jobs.cleanupMessage'),
    secondMessage: t(retention ? 'diagnostics.retentionCleanSecondMessage' : 'jobs.cleanupSecondMessage'),
    confirmText,
    confirmLabel: t(retention ? 'diagnostics.retentionCleanAction' : 'jobs.cleanupAction'),
    previewLabel: t('cleanup.preview'),
    cancelLabel: t('common.cancel'),
    danger: true,
    loadPreview: async () => {
      const response = await cleanupRequest(previewPath, selection);
      if (!response?.data?.preview_id || !response?.csrf_token) throw new Error(t('common.actionUnconfirmed'));
      return { data: response.data, csrf: response.csrf_token };
    },
    previewContent: describe,
    canPreviewAgain,
    revokePreview: async (preview) => {
      if (!sameSession()) return;
      try { await api.post(cancelPath, {preview_id: preview.data.preview_id}, false, csrfHeaders(preview)); }
      catch (error) {
        if (sameSession() && error?.safe?.code !== 'cleanup_preview_unavailable') toast(t('cleanup.revokeUnconfirmed'), 'error');
      }
    },
    onConfirm: async ({preview, isActive}) => {
      let result;
      try {
        result = await cleanupRequest(confirmPath, { preview_id: preview.data.preview_id, confirm: confirmText }, false, csrfHeaders(preview));
        if (result?.ok !== true || !result.data) throw new Error('Unconfirmed response');
      } catch (error) {
        if (!isActive() && sameSession()) toast(canPreviewAgain(error) ? error.safe.message : t('common.actionUnconfirmed'), 'error');
        throw error;
      }
      if (!isActive() && sameSession()) toast(t('cleanup.completedElsewhere'));
      try { await onDone?.(result, isActive); }
      catch { if (isActive()) toast(t('cleanup.refreshFailed'), 'error'); }
    },
  });
}
