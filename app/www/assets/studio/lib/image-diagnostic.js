import { t } from '../i18n.js';

const states = new Set(['not_observed', 'rejected', 'accepted', 'unknown']);
const kinds = new Set(['validation','auth','rate_limit','queue_full','local_budget','timeout','network','protocol','upstream','other']);
const transports = new Set(['connect_timeout','pool_timeout','read_timeout','write_timeout','connect_error','read_error','write_error','remote_protocol','other']);

export function safeSubmission(value) {
  if (!value || !states.has(value.state) || !kinds.has(value.kind)) return null;
  const result = {state: value.state, kind: value.kind};
  if (Number.isInteger(value.http_status) && value.http_status >= 100 && value.http_status <= 599) result.http_status = value.http_status;
  if (transports.has(value.transport)) result.transport = value.transport;
  return result;
}

const rejectionHints = new Map([
  ['invalid_request','validation'], ['auth_failed','auth'], ['provider_rate_limited','rate_limit'],
  ['connection_failed','network'], ['connection_timeout','timeout'], ['local_budget','local_budget'],
  ['queue_full','queue_full'], ['upstream_rejected','other'], ['model_unavailable','modelUnavailable'],
  ['content_filtered','contentFiltered'],
]);
const aggregateFailures = new Set(['all_providers_failed', 'image_provider_failure', 'custom_provider_failure', 'image_submit_rejected']);

export function imageDiagnosticHint(job) {
  const latestAttempt = job?.attempts?.at(-1)?.detail?.submission;
  const event = job?.events?.find(item => item.event_type === 'image_submission_diagnostic');
  const facts = safeSubmission(job?.submission || latestAttempt || event?.payload?.submission);
  const rejection = rejectionHints.get(job?.error_category);
  if (!facts) {
    // Summary rows have no attempts/events. Only translate a recorded, typed
    // rejection. Do not infer a status or new retry rights for historical rows.
    return job?.kind === 'image' && job.gateway_stage === 'provider_submit'
      && aggregateFailures.has(job.error_code) && rejection ? t('imageDiagnostic.' + rejection) : '';
  }
  const phase = {image_submit_ambiguous: 'ambiguous', image_provider_result_unresolved: 'accepted',
    image_delivery_failed: 'delivery'}[job.code || job.error_code];
  // An HTTP response or a transport timeout is never proof of non-acceptance.
  const hint = phase || ({unknown:'ambiguous', accepted:'accepted'})[facts.state] || rejection || facts.kind;
  const key = 'imageDiagnostic.' + hint;
  const translated = t(key);
  const base = translated !== key ? translated : t('imageDiagnostic.other');
  const observed = facts.http_status ? t('imageDiagnostic.submitHttp') + ' HTTP ' + facts.http_status
    : facts.transport ? t('imageDiagnostic.transport.' + facts.transport) : '';
  return observed ? base + ' (' + observed + ')' : base;
}
