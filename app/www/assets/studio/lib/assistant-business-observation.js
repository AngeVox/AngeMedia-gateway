import { t } from '../i18n.js';

// Only the server's run-linked observation is evidence. Do not derive status
// from free text, tool names, or the presence of a card elsewhere in the chat.
export function businessObservationKey(observation) {
  if (!observation || observation.answer_is_receipt !== false) return '';
  const count = observation.proposal_revision_count;
  if (observation.version === 0 || (observation.version === 1 && count === null)) {
    return 'assistantChat.businessUnverified';
  }
  if (observation.version !== 1 || observation.cleanup !== 'not_available'
      || observation.media_execution !== 'human_confirmation_required'
      || !['search_only', 'read_or_propose'].includes(observation.scope)
      || !Number.isSafeInteger(count) || count < 0) return 'assistantChat.businessUnverified';
  if (observation.scope === 'search_only' && count === 0) return ''; // Search already has a source/verification label.
  if (count === 0 && observation.scope === 'read_or_propose' && observation.receipts_complete !== false
      && observation.proposal_write_outcome === 'rejected_without_commit') return 'assistantChat.businessRejected';
  if (count > 0 && observation.scope === 'read_or_propose' && observation.receipts_complete !== false
      && observation.proposal_write_outcome === 'rejected_after_commit') return 'assistantChat.businessRejectedAfterCommit';
  return count === 0 ? 'assistantChat.businessNoProposal'
    : 'assistantChat.businessProposals';
}

export const isRejectedBusinessKey = (key) =>
  ['assistantChat.businessRejected', 'assistantChat.businessRejectedAfterCommit'].includes(key);

export function businessObservationText(observation) {
  const key = businessObservationKey(observation);
  return key ? t(key).replace('{count}', String(observation.proposal_revision_count)) : '';
}
