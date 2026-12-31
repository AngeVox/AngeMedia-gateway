import { api } from '../api.js';
import { captureSessionScope } from '../auth.js';
import { button } from './buttons.js';
import { el } from './dom.js';
import { confirmModal, containModalFocus, lockModalScroll } from './modal.js?v=web-studio-2j';
import { t, getLanguage } from '../i18n.js';
import { safeText } from '../lib/security.js';
import { assistantMessageContent, rejectedReplyDisclosures } from './assistant-message-content.js';
import { AssistantChatController } from '../lib/assistant-chat-controller.js';
import { isTerminalRun } from '../lib/assistant-run-observer.js';
import { runText, runSummary } from '../lib/assistant-run-copy.js';
import { createAssistantSettings } from './assistant-settings.js?v=web-studio-2j';
import { assistantActions } from './assistant-actions.js';
import { assistantProgress } from './assistant-progress.js';
import { assistantSearchComposer, assistantSearchSources, assistantSearchCommentary } from './assistant-search.js';
import { assistantModelChoice } from './assistant-model-choice.js';
import { businessObservationKey, businessObservationText, isRejectedBusinessKey } from '../lib/assistant-business-observation.js';

function businessStatus(observation) {
  const key = businessObservationKey(observation);
  if (!key) return null;
  const copy = el('p', { class: 'card-subtitle assistant-business-observation' }, businessObservationText(observation));
  if (isRejectedBusinessKey(key)) copy.classList.add('assistant-business-warning');
  else if (key === 'assistantChat.businessProposals') copy.classList.add('assistant-business-saved');
  // Routine negative receipts stay available without interrupting creative chat.
  return key === 'assistantChat.businessNoProposal'
    ? el('details', { class: 'assistant-business-details' }, el('summary', {}, t('assistantChat.businessNoProposalSummary')), copy)
    : copy;
}

function failedTurn(state) {
  if (state.legacyMode || !state.session || state.pending || state.run?.session_id !== state.session.id
      || !['failed', 'refused', 'timed_out', 'budget_exceeded'].includes(state.run.status)) return null;
  return state.messages.find(item => item.id === state.run.user_message_id && item.role === 'user' && item.content);
}

export function openAssistantChat() {
  const existing = document.querySelector('[data-assistant-dialog]');
  if (existing) {
    [...existing.querySelectorAll('button,textarea')].find((node) => !node.disabled && node.getClientRects().length)?.focus();
    return;
  }
  const previousFocus = document.activeElement;
  const releaseScroll = lockModalScroll();
  const overlay = el('div', { class: 'modal-overlay', dataset: { assistantDialog: 'true' } });
  const sessionTarget = el('div', { class: 'assistant-chat-sessions', id: 'assistant-chat-sessions' });
  const messages = el('div', { class: 'assistant-chat-messages', role: 'log', ariaLabel: t('assistantChat.history') });
  const rejectedReplies = rejectedReplyDisclosures();
  const progress = el('div', { class: 'assistant-chat-progress' });
  const sourcesTarget = el('div', { class: 'assistant-chat-search-sources' });
  const status = el('p', { class: 'assistant-chat-status', role: 'status', ariaLive: 'polite' });
  const input = el('textarea', { class: 'assistant-chat-input', rows: 2, maxLength: 8000,
    placeholder: t('assistantChat.placeholder'), ariaLabel: t('assistantChat.placeholder') });
  const older = button(runText('older'), { size: 'sm', onClick: () => controller.older() });
  const send = button(t('assistantChat.send'), { variant: 'primary', onClick: submit });
  const search = assistantSearchComposer({ getPrompt: () => input.value, onChange: () => render(controller.state) });
  const model = assistantModelChoice({ api, isCurrent: captureSessionScope(), onChange: () => render(controller.state) });
  const stop = button(runText('stop'), { variant: 'danger', onClick: () => controller.cancel() });
  const retry = button(runText('retry'), { onClick: () => controller.retry() });
  const editFailed = button(t('assistantChat.editFailed'), { size: 'sm', onClick: () => {
    const message = failedTurn(controller.state);
    if (!message || input.disabled || input.value) return;
    // Restore only this turn's text, never its model/search choice, and never send.
    search.reset(); model.reset(); input.value = message.content;
    controller.editDraft(input.value); render(controller.state); input.focus();
  } });
  const historyToggle = button(t('assistantChat.history'), { size: 'sm', onClick: () => toggleHistory(!sessionTarget.classList.contains('is-open')) });
  historyToggle.classList.add('assistant-history-toggle');
  historyToggle.setAttribute('aria-controls', sessionTarget.id);
  function toggleHistory(open) {
    sessionTarget.classList.toggle('is-open', open);
    historyToggle.setAttribute('aria-expanded', String(open));
  }
  toggleHistory(false);
  const fork = button(runText('copyLegacy'), { onClick: () => controller.copyLegacy() });
  const fresh = button(t('assistantChat.newSession'), { size: 'sm', onClick: () => { controller.fresh(); toggleHistory(false); input.focus(); } });
  const knowledge = button(runText('knowledge'), { onClick: () => controller.knowledge(input.value) });
  const knowledgeTarget = el('div', { class: 'assistant-chat-knowledge' });
  const conversation = el('div', { class: 'assistant-chat-conversation' }, older, messages, progress, sourcesTarget);
  const controller = new AssistantChatController(api, sessionStorage, render, getLanguage().startsWith('zh') ? 'zh' : 'en', captureSessionScope());
  const proposals = assistantActions(api, (error) => controller.fail(error), close);
  conversation.append(proposals.node, knowledgeTarget);
  let lastMessages = '', lastSessions = '', lastProgress = '', lastSessionId;
  let settingsView = null, closed = false;
  const settingsTarget = el('div', { class: 'assistant-chat-settings', hidden: true });
  const settingsButton = button(t('assistantChat.settings'), { onClick: showSettings });

  function showSettings() {
    if (settingsView) return;
    model.reset();
    search.reset();
    render(controller.state);
    settingsView = createAssistantSettings({
      onClose: hideSettings,
      closeLabel: t('assistantSettings.backToChat'),
      onSaved: () => { if (!closed) return controller.refreshRuntime(); },
    });
    [...dialog.children].forEach((node) => { node.hidden = true; });
    settingsTarget.replaceChildren(settingsView.node); settingsTarget.hidden = false;
    dialog.classList.add('is-settings');
    dialog.removeAttribute('aria-labelledby'); dialog.setAttribute('aria-label', t('assistantSettings.title'));
    settingsView.focus();
  }
  function hideSettings() {
    settingsView?.dispose(); settingsView = null;
    settingsTarget.replaceChildren();
    [...dialog.children].forEach((node) => { node.hidden = false; });
    settingsTarget.hidden = true; dialog.classList.remove('is-settings');
    dialog.removeAttribute('aria-label'); dialog.setAttribute('aria-labelledby', 'assistant-dialog-title');
    if (settingsButton.isConnected) settingsButton.focus();
  }

  function submit() {
    const value = input.value;
    if (!search.valid || (search.active && model.active)) return;
    const task = controller.submit(value, { webSearchQuery: search.query, modelSelection: model.selection, modelSelectionLabel: model.label });
    if (controller.state.pending?.message === value.trim()) { input.value = ''; search.reset(); model.reset(); }
    task.catch((error) => controller.fail(error));
  }
  function render(state) {
    proposals.setContext(state.owner, state.session?.id, state.legacyMode);
    const locked = state.runtime.state === 'authentication_expired';
    if (locked || state.session?.id !== lastSessionId) { input.value = ''; search.reset(); model.reset(); }
    if (locked) delete state.rejectedDraft;
    else if (state.rejectedDraft != null) {
      input.value = state.rejectedDraft;
      delete state.rejectedDraft;
      search.reset();  // A corrected draft needs fresh permission to go online.
      model.reset();   // Restored text isn't a new exact-model approval.
    }
    const busy = state.loading || state.submitting || !!state.pending || locked;
    const running = state.run && !isTerminalRun(state.run);
    search.render({ available: state.webSearchAvailable && !state.legacyMode, disabled: busy || !!running || !state.runtime.can_submit || model.active });
    model.render({ available: !state.legacyMode && !locked, disabled: busy || !!running || !state.runtime.can_submit || search.active,
      pendingIntent: state.pending });
    if (state.session?.id !== lastSessionId && !state.pending) search.reset();
    editFailed.hidden = busy || !failedTurn(state);
    editFailed.disabled = !!input.value;
    send.disabled = busy || !!running || state.legacyMode || !state.runtime.can_submit || !search.valid || (search.active && model.active);
    input.disabled = busy || state.legacyMode;
    fresh.disabled = state.loading || state.submitting || !!state.pending || locked;
    stop.hidden = !running || state.legacyMode; stop.disabled = state.submitting;
    retry.hidden = !state.pending && !state.disconnected; retry.disabled = state.submitting;
    retry.textContent = runText(state.pending ? 'retry' : 'reconnect');
    fork.hidden = !state.legacyMode; fork.disabled = state.submitting;
    older.hidden = !state.hasOlder || state.legacyMode; older.disabled = state.loading;
    knowledge.hidden = state.runtime.can_submit || state.legacyMode;
    knowledge.disabled = state.loading || !state.owner || state.error === 'authentication_expired';
    status.textContent = state.legacyMode ? runText('legacyHint') : runSummary(state);
    const sessionKey = JSON.stringify([state.sessions, state.legacy, state.session?.id, busy]);
    if (sessionKey !== lastSessions) {
      lastSessions = sessionKey; sessionTarget.textContent = '';
      for (const [title, list, legacyMode] of [[runText('personal'), state.sessions, false], [runText('legacy'), state.legacy, true]]) {
        if (legacyMode && !list.length) continue;
        sessionTarget.append(el('strong', { class: 'assistant-chat-history-label' }, title));
        if (!list.length) sessionTarget.append(el('p', { class: 'card-subtitle' }, t('assistantChat.noSessions')));
        list.forEach((item) => sessionTarget.append(el('article', { class: `assistant-chat-session ${item.id === state.session?.id ? 'is-active' : ''}` },
          el('button', { type: 'button', class: 'assistant-chat-session-main', disabled: busy,
            onclick: () => { toggleHistory(false); if (historyToggle.getClientRects().length) historyToggle.focus(); controller.open(item.id, legacyMode); } }, el('strong', {}, safeText(item.title, 120))),
          legacyMode ? null : button(t('assistantChat.deleteSession'), { size: 'sm', variant: 'danger', disabled: busy,
            onClick: () => confirmModal({ title: t('assistantChat.deleteSessionTitle'), message: t('assistantChat.deleteSessionMessage'),
              confirmLabel: t('assistantChat.deleteSessionConfirm'), cancelLabel: t('common.cancel'), danger: true,
              onConfirm: () => controller.remove(item.id) }) }))));
      }
    }
    const sessionId = state.session?.id;
    const sessionChanged = sessionId !== lastSessionId;
    // History readback adds server metadata to the same visible reply. Do not
    // replace a source disclosure (or a focused link) just because that arrived.
    const messageKey = JSON.stringify(state.messages, ['id', 'role', 'content', 'web_search',
      'source_kind', 'status', 'fetched_at', 'sources', 'url', 'title', 'snippet',
      'search_interpretation', 'points', 'text', 'source_ids',
      'business_observation', 'version', 'answer_is_receipt', 'scope', 'cleanup',
      'media_execution', 'proposal_revision_count', 'proposal_revisions', 'action_id', 'receipts_complete', 'proposal_write_outcome']);
    if (sessionChanged || messageKey !== lastMessages) {
      const bottom = conversation.scrollTop + conversation.clientHeight >= conversation.scrollHeight - 80;
      lastSessionId = sessionId;
      lastMessages = messageKey;
      const focusedReply = rejectedReplies.beforeRender(locked);
      messages.textContent = '';
      if (!state.messages.length) messages.append(el('div', { class: 'assistant-chat-empty' }, el('p', {}, runText('empty')),
        button(runText('example'), { onClick: () => { input.value = runText('example'); controller.editDraft(input.value); input.focus(); } })));
      state.messages.forEach((message) => {
        const fromUser = message.role === 'user';
        const record = fromUser ? null : businessStatus(message.business_observation);
        const committedOrRejected = record?.classList.contains('assistant-business-warning') || record?.classList.contains('assistant-business-saved');
        // The server receipt precedes model prose whenever a proposal was saved or rejected.
        const reply = committedOrRejected
          ? rejectedReplies.render([state.owner, sessionId, state.legacyMode, message.id], message.content)
          : message.web_search ? el('p', { class: 'assistant-chat-content' }, message.content)
          : assistantMessageContent(message.content || (fromUser ? '' : runText('invalid_tool_protocol')), { format: !fromUser });
        messages.append(el('article', { class: `assistant-chat-message assistant-chat-message-${fromUser ? 'user' : 'assistant'}` },
          el('p', { class: 'assistant-chat-role' }, t(fromUser ? 'assistantChat.user' : 'assistantChat.assistant')),
          committedOrRejected ? record : null,
          reply,
          fromUser ? null : assistantSearchCommentary(message.web_search, message.search_interpretation),
          fromUser ? null : assistantSearchSources(message.web_search),
          committedOrRejected ? null : record));
      });
      if (!sessionChanged) rejectedReplies.restoreFocus(focusedReply);
      if (sessionChanged || bottom) conversation.scrollTop = conversation.scrollHeight;
    }
    const progressKey = JSON.stringify([state.events, state.run]);
    if (progressKey !== lastProgress) {
      lastProgress = progressKey;
      const expanded = progress.querySelector('details')?.open;
      progress.textContent = '';
      const timeline = assistantProgress(state.events, state.run, !!expanded);
      if (timeline) progress.append(timeline);
      const observation = state.run && isTerminalRun(state.run) && !state.run.answer
        && businessStatus(state.run.output?.business_observation);
      if (observation) progress.append(observation);
      // A terminal run without an answer (e.g. timeout) can still have a search observation.
      const sources = !state.run?.answer && assistantSearchSources(state.run?.output?.web_search, !!sourcesTarget.querySelector('details')?.open);
      sourcesTarget.replaceChildren(...(sources ? [sources] : []));
    }
    knowledgeTarget.textContent = '';
    if (state.knowledge && !state.knowledge.length) knowledgeTarget.append(el('p', { class: 'card-subtitle', role: 'status' }, t('assistantChat.noKnowledgeMatch')));
    if (state.knowledge?.length) knowledgeTarget.append(el('strong', {}, runText('knowledgeTitle')),
      ...state.knowledge.map((item) => assistantMessageContent(item.summary || item.title)));
  }
  function close() {
    if (closed) return;
    closed = true; settingsView?.dispose();
    model.reset();
    window.removeEventListener('hashchange', close);
    proposals.controller.close(); controller.close(); document.removeEventListener('keydown', keys); overlay.remove();
    releaseScroll();
    if (previousFocus?.isConnected) previousFocus.focus();
  }
  function keys(event) {
    if (!overlay.isConnected || document.querySelector('dialog[open]')
        || [...document.querySelectorAll('.modal-overlay')].at(-1) !== overlay) return;
    if (event.key === 'Escape') { event.preventDefault(); if (settingsView) hideSettings(); else close(); }
    containModalFocus(overlay, event);
  }
  input.addEventListener('input', () => { controller.editDraft(input.value); editFailed.disabled = !!input.value; if (search.active) render(controller.state); });
  input.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing && event.keyCode !== 229) { event.preventDefault(); submit(); }
  });
  const dialog = el('div', { class: 'modal assistant-chat-modal', role: 'dialog', ariaModal: 'true', 'aria-labelledby': 'assistant-dialog-title' },
    el('div', { class: 'prompt-copilot-header' }, el('h2', { id: 'assistant-dialog-title' }, t('assistantChat.title')),
      el('div', { class: 'action-row' }, settingsButton, button(t('common.close'), { onClick: close }))),
    el('p', { class: 'modal-copy' }, runText('privacy'), ' ', t('assistantChat.answerNotReceipt')),
    el('div', { class: 'assistant-chat-shell' },
      el('aside', { class: 'assistant-chat-sidebar' }, el('div', { class: 'assistant-chat-sidebar-head' }, el('strong', { class: 'assistant-history-heading' }, t('assistantChat.history')), historyToggle, fresh), sessionTarget),
      el('section', { class: 'assistant-chat-main' }, conversation, status,
        el('div', { class: 'assistant-chat-composer' }, input, el('div', { class: 'assistant-chat-options' }, search.node, model.node),
          el('div', { class: 'action-row assistant-chat-actions' }, fork, knowledge, retry, stop, editFailed, send)))),
    settingsTarget);
  overlay.append(dialog);
  document.body.append(overlay); document.addEventListener('keydown', keys);
  window.addEventListener('hashchange', close, { once: true });
  render(controller.state); dialog.tabIndex = -1; dialog.focus();
  controller.init().then(() => {
    if (!closed && !settingsView && document.activeElement === dialog && !input.disabled) input.focus();
  });
}
